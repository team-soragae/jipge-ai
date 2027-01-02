"""공고 내용 질문의 짧은 답을 LLM으로 쓴다. (Part: 에이전트 / 담당: 소민)

LLM은 답에 쓴 문단의 번호와 짧은 답만 낸다. 링크와 안내 문장은 코드가 붙인다(notice_text.py).
고른 문단에 없는 숫자가 나온 답은 버린다(REQ-035). 그때는 원문 링크를 안내한다.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any

from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, ConfigDict, Field

from app.agent.intent_llm import INTENT_MODEL, IntentLLMSettings
from app.agent.llm_call import call_model
from app.agent.llm_limit import take_llm_call
from app.agent.notice_text import name_document
from app.agent.prompts import NOTICE_PROMPT
from app.core.config import get_settings

logger = logging.getLogger(__name__)

# [확인] 의도 분류와 같은 모델로 시작한다. 이 작업으로 다른 모델과 비교하지 않았다
NOTICE_MODEL = INTENT_MODEL
NOTICE_TIMEOUT_SECONDS = 15.0

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
# "20만", "3억 4,500만", "5천만". "1 만 19세"의 "만"은 나이를 말하는 것이라 단위가 아니다
_UNITS = r"(?:[ \t]*(?:억|만(?![ \t]*\d+[ \t]*세)|천|백))+"
MONEY = re.compile(
    rf"{_NUMBER}{_UNITS}(?:[ \t]*{_NUMBER}{_UNITS})*(?:[ \t]*{_NUMBER}(?=[ \t]*원))?(?:[ \t]*원)?"
    rf"|{_NUMBER}[ \t]*원"
)
PERCENT = re.compile(rf"{_NUMBER}[ \t]*(?:%p?|퍼센트)")
# 공고문의 "(24,500)만원"
BRACKETED = re.compile(rf"\(({_NUMBER})\)(?=[ \t]*(?:억|만|천|원))")
# 표에서 단위 없이 적힌 금액 "4,576,036"과, 단위를 따로 적은 머리글 "총자산가액(만원)"
BARE_MONEY = re.compile(
    r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d,.]*\d)(?![ \t]*(?:억|만|천|백|원|%|퍼센트))"
)
UNIT_HEADER = re.compile(r"\(\s*(?:단위\s*:?\s*)?(원|천원|만원|백만원)\s*\)")
MIN_BARE_WON = 1_000_000  # 단위 표시가 없을 때 원으로 볼 금액. 이보다 작으면 만원일 수 있다
# "2순위", "2,3순위", "1·2순위"
RANK = re.compile(r"(\d(?:\s*[,·~]\s*\d)*)\s*순위")
LINK = re.compile(r"https?://|www\.")


class NoticeAnswer(BaseModel):
    """공고 내용 질문에 대한 짧은 답."""

    model_config = ConfigDict(extra="forbid")

    # 순서를 바꾸지 않는다. 문단과 순위를 먼저 정해야 그것을 보고 답을 쓴다
    passages: list[int] = Field(
        description="질문의 답이 들어 있는 문단의 number. 답이 없으면 빈 목록"
    )
    ranks: list[int] = Field(
        description="답에 쓸 기준이 적용되는 순위의 숫자. 문단에 순위가 없으면 빈 목록"
    )
    answer: str = Field(description="고른 문단으로 쓴 짧은 답. 고른 문단이 없으면 빈 글")


# (질문, 공고 문단) → 답
NoticeLLM = Callable[[str, list[dict[str, Any]]], Awaitable[NoticeAnswer]]


def make_material(passages: list[dict[str, Any]]) -> str:
    """LLM에 보낼 문단. 필드를 하나씩 골라 내부 ID, 검색 점수, 링크가 섞이지 않게 한다."""
    return json.dumps(
        [
            {
                "number": number,
                "document": name_document(passage),
                "clause": passage["clause"],
                "text": passage["content"],
            }
            for number, passage in enumerate(passages, start=1)
        ],
        ensure_ascii=False,
    )


def check_answer(result: NoticeAnswer, passages: list[dict[str, Any]]) -> None:
    """쓸 수 없는 답이면 ValueError를 낸다. 문구에는 이유만 적고 답변 내용은 넣지 않는다.

    금액과 %는 단위까지 고른 문단과 같아야 한다. 날짜, 나이처럼 나머지는 숫자만 비교한다.
    문단에 있는 숫자를 다른 대상에 붙인 것은 찾지 못한다.
    """
    if any(not 1 <= number <= len(passages) for number in result.passages):
        raise ValueError("UNKNOWN_PASSAGE")
    if not result.passages:  # 답이 없다고 판단했다. answer는 쓰지 않는다
        return
    if not result.answer.strip():
        raise ValueError("EMPTY")
    if LINK.search(result.answer):
        raise ValueError("LINK")
    chosen = [passages[number - 1] for number in result.passages]
    source = "\n".join(
        part for p in chosen for part in (p["source_title"], p["clause"], p["content"]) if part
    )
    if set(result.ranks) - _ranks(source):
        raise ValueError("UNKNOWN_RANK")
    source = BRACKETED.sub(r"\1", source)
    in_tables = {money for p in chosen for money in _table_money(p["content"])}
    if _find(MONEY, result.answer) - _find(MONEY, source) - in_tables:
        raise ValueError("UNKNOWN_MONEY")
    if _find(PERCENT, result.answer) - _find(PERCENT, source):
        raise ValueError("UNKNOWN_PERCENT")
    if _numbers(result.answer) - _numbers(source):
        raise ValueError("UNKNOWN_NUMBER")


def add_rank(result: NoticeAnswer) -> str:
    """금액이나 %를 말하면서 순위를 빠뜨린 답에 순위를 붙인다.

    순위마다 기준이 다른데 순위가 없으면 모두에게 적용되는 기준으로 읽힌다.
    순위가 여럿이면 어느 기준이 어느 순위 것인지 코드가 알 수 없어 붙이지 않는다.
    """
    text = result.answer.strip()
    ranks = set(result.ranks)
    if len(ranks) != 1 or "순위" in text or not (MONEY.search(text) or PERCENT.search(text)):
        return text
    return f"{text}\n이 기준은 {ranks.pop()}순위에 적용돼요."


def _ranks(text: str) -> set[int]:
    return {int(number) for found in RANK.findall(text) for number in re.findall(r"\d", found)}


def _find(pattern: re.Pattern[str], text: str) -> set[str]:
    """쉼표와 공백만 빼고 적힌 모양 그대로 모은다."""
    return {
        re.sub(r"[,\s]", "", found).replace("퍼센트", "%").removesuffix("원")
        for found in pattern.findall(text)
    }


def _table_money(text: str) -> set[str]:
    """표에 단위 없이 적힌 금액에 단위를 붙여 모은다. 단위가 분명하지 않으면 모으지 않는다.

    머리글의 단위가 하나면 그 단위다. 여럿이면 어느 칸의 단위인지 알 수 없다.
    머리글이 없으면 백만이 넘는 금액만 원으로 본다.
    """
    numbers = {found.replace(",", "") for found in BARE_MONEY.findall(text)}
    units = set(UNIT_HEADER.findall(text))
    if len(units) > 1:
        return set()
    if units:
        unit = units.pop().removesuffix("원")
        return {f"{number}{unit}" for number in numbers}
    return {number for number in numbers if int(number) >= MIN_BARE_WON}


def _numbers(text: str) -> set[int]:
    """숫자만 모은다. "2026.12.01"과 "2026년 12월 1일"은 같게 본다."""
    return {int(number) for number in re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def make_notice_llm(
    model: Runnable[Any, Any],
    timeout_seconds: float,
    before_call: Callable[[], Awaitable[None]] | None = None,
) -> NoticeLLM:
    async def call(question: str, passages: list[dict[str, Any]]) -> NoticeAnswer:
        def check(result: NoticeAnswer) -> None:
            try:
                check_answer(result, passages)
            except ValueError as error:
                logger.warning("공고 답변을 쓰지 않음: %s", error)
                raise

        return await call_model(
            model,
            [
                ("system", NOTICE_PROMPT),
                ("human", f"[공고 문단]\n{make_material(passages)}\n\n[질문]\n{question}"),
            ],
            NoticeAnswer,
            model_name=NOTICE_MODEL,
            operation="answer_notice",
            timeout_seconds=timeout_seconds,
            before_call=before_call,
            check=check,
        )

    return call


@lru_cache
def get_notice_llm() -> NoticeLLM | None:
    """Gemini를 한 번만 만들어 다시 쓴다. 스위치가 꺼졌거나 키가 없으면 None(원문 안내)."""
    settings = IntentLLMSettings()
    if not get_settings().llm_on or not settings.google_api_key:
        return None
    model = ChatGoogleGenerativeAI(
        model=NOTICE_MODEL,
        api_key=settings.google_api_key,
        thinking_level="minimal",
        timeout=NOTICE_TIMEOUT_SECONDS,
        max_retries=0,  # 다시 부르지 않고 원문을 안내한다
    )
    return make_notice_llm(
        model.with_structured_output(NoticeAnswer, method="json_schema"),
        NOTICE_TIMEOUT_SECONDS,
        before_call=lambda: take_llm_call(settings.daily_call_limit),
    )
