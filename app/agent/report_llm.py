"""위험분석 보고서 질문의 설명을 LLM으로 쓴다. (Part: 에이전트 / 담당: 소민)

LLM은 질문에 대한 짧은 답과, 질문에 맞는 조항의 번호와 설명만 낸다.
등급, 이유, 확인할 일, 법령명, 링크, 고지는 코드가 붙인다(report_text.py).
답에 자료에 없는 숫자나 조항, 쓰면 안 되는 표현이 있으면 버린다. 그때는 report_text.py의
고정 답변을 쓴다.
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
from app.agent.prompts import REPORT_PROMPT
from app.agent.report_text import clean_summary
from app.core.config import get_settings

logger = logging.getLogger(__name__)

# [확인] 의도 분류와 같은 모델로 시작한다. 이 작업으로 다른 모델과 비교하지 않았다
REPORT_MODEL = INTENT_MODEL
REPORT_TIMEOUT_SECONDS = 15.0

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# "2억 4천만"처럼 바꿔 쓴 금액. 숫자만 보면 "2"와 "4"라 자료에 있는 다른 숫자와 섞인다
SHORT_MONEY = re.compile(r"\d\s*(?:억|천만|백만|만|천)")
ARTICLE = re.compile(r"제\d+조(?:의\d+)?")
# 안전 표현과 계약 여부 단정(prompt-policy 5.1절)
# "계약해도 되는지 판단할 수 없어요"처럼 거절하는 말은 막지 않는다
BANNED = re.compile(
    r"안전"
    r"|계약\s*(?:을\s*)?(?:해도|하셔도)\s*(?:돼|됩|된다(?!고)|괜찮(?!은지)|좋(?!은지)|무방)"
    r"|계약\s*(?:을\s*)?(?:하면|하시면)\s*안\s*(?:돼|됩|된다(?!고))"
    r"|계약\s*(?:을\s*)?하지\s*(?:마|않는\s*것이)"
)


class LawNote(BaseModel):
    """고른 조항과 그 설명."""

    model_config = ConfigDict(extra="forbid")

    number: int = Field(description="laws에 있는 조항의 number")
    explanation: str = Field(description="그 조항이 정한 내용을 쉽게 푼 한 문장")


class ReportAnswer(BaseModel):
    """보고서 질문에 대한 짧은 답."""

    model_config = ConfigDict(extra="forbid")

    # 순서를 바꾸지 않는다. 조항을 먼저 골라야 고른 조항을 보고 답을 쓴다
    laws: list[LawNote] = Field(
        max_length=2, description="질문을 직접 다루는 조항. 맞는 조항이 없으면 빈 목록"
    )
    answer: str = Field(description="질문에 대한 답 1~2문장")


# (질문, 보고서 내용, 법령 조항) → 설명
ReportLLM = Callable[[str, dict[str, Any], list[dict[str, Any]]], Awaitable[ReportAnswer]]


def make_material(data: dict[str, Any], passages: list[dict[str, Any]]) -> str:
    """LLM에 보낼 자료. 필드를 하나씩 골라 내부 ID와 검색 점수가 새지 않게 한다."""
    report = {
        "address": data["address_masked"],
        "overall_level": data["overall_level_label"],
        "summary": clean_summary(data),
        "findings": [
            {
                "title": finding["title"],
                "level": finding["level_label"],
                "explanation": finding["explanation"],
                "evidence": finding["evidence"],
                "action": finding["action"],
            }
            for finding in data["findings"]
        ],
        "unchecked_items": data["unchecked_items"],
    }
    laws = [
        {
            "number": number,
            "law_name": passage["law_name"],
            "article": passage["article"],
            "title": passage["title"],
            "text": passage["text"],
        }
        for number, passage in enumerate(passages, start=1)
    ]
    return json.dumps({"report": report, "laws": laws}, ensure_ascii=False)


def check_answer(result: ReportAnswer, material: str, passages: list[dict[str, Any]]) -> None:
    """쓸 수 없는 답이면 ValueError를 낸다. 문구에는 이유만 적고 답변 내용은 넣지 않는다.

    자료 어디에도 없는 숫자를 막는다. 자료에 있는 숫자를 다른 항목에 붙인 것은 찾지 못한다.
    """
    if any(not 1 <= law.number <= len(passages) for law in result.laws):
        raise ValueError("UNKNOWN_LAW")
    articles = [passages[law.number - 1]["article"] for law in result.laws]
    _check_text(result.answer, material, set(articles))
    for law, article in zip(result.laws, articles, strict=True):
        _check_text(law.explanation, material, {article})


def _check_text(text: str, material: str, articles: set[str]) -> None:
    """LLM이 쓴 글 하나를 검사한다. articles는 이 글에서 말해도 되는 조항이다."""
    if not text.strip():
        raise ValueError("EMPTY")
    if BANNED.search(text):
        raise ValueError("BANNED_EXPRESSION")
    if SHORT_MONEY.search(text):
        raise ValueError("CHANGED_MONEY")
    if set(ARTICLE.findall(text)) - articles:
        raise ValueError("UNSELECTED_ARTICLE")
    if _numbers(text) - _numbers(material):
        raise ValueError("UNKNOWN_NUMBER")


def _numbers(text: str) -> set[str]:
    return {number.replace(",", "") for number in NUMBER.findall(text)}


def make_report_llm(
    model: Runnable[Any, Any],
    timeout_seconds: float,
    before_call: Callable[[], Awaitable[None]] | None = None,
) -> ReportLLM:
    async def call(
        question: str, data: dict[str, Any], passages: list[dict[str, Any]]
    ) -> ReportAnswer:
        material = make_material(data, passages)

        def check(result: ReportAnswer) -> None:
            try:
                check_answer(result, material, passages)
            except ValueError as error:
                logger.warning("보고서 답변을 쓰지 않음: %s", error)
                raise

        return await call_model(
            model,
            [("system", REPORT_PROMPT), ("human", f"[자료]\n{material}\n\n[질문]\n{question}")],
            ReportAnswer,
            model_name=REPORT_MODEL,
            operation="answer_report",
            timeout_seconds=timeout_seconds,
            before_call=before_call,
            check=check,
        )

    return call


@lru_cache
def get_report_llm() -> ReportLLM | None:
    """Gemini를 한 번만 만들어 다시 쓴다. 스위치가 꺼졌거나 키가 없으면 None(고정 답변)."""
    settings = IntentLLMSettings()
    if not get_settings().llm_on or not settings.google_api_key:
        return None
    model = ChatGoogleGenerativeAI(
        model=REPORT_MODEL,
        api_key=settings.google_api_key,
        thinking_level="minimal",
        timeout=REPORT_TIMEOUT_SECONDS,
        max_retries=0,  # 다시 부르지 않고 고정 답변을 쓴다
    )
    return make_report_llm(
        model.with_structured_output(ReportAnswer, method="json_schema"),
        REPORT_TIMEOUT_SECONDS,
        before_call=lambda: take_llm_call(settings.daily_call_limit),
    )
