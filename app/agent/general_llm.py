"""맡을 작업이 없는 말에 LLM으로 답한다. (Part: 에이전트 / 담당: 소민)

일반 주거 질문에는 용어와 절차만 설명하고, 나머지는 질문에 맞춰 거절하거나 되묻는다(REQ-018).
법률 판단이나 자료에 없는 법률 용어를 묻는 말은 LLM이 고르기만 하고 고정 문장으로 답한다.
Tool 결과가 없는 답이라 숫자를 말하면 근거가 없다. 질문에 없던 숫자나 쓰면 안 되는 표현이 있으면
답을 버린다. 그때는 부르는 쪽이 고정 안내 문장을 쓴다.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from functools import lru_cache
from typing import Any

from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, ConfigDict, Field

from app.agent.history import make_history, user_words
from app.agent.intent_llm import INTENT_MODEL, IntentLLMSettings
from app.agent.llm_call import call_model
from app.agent.llm_limit import take_llm_call
from app.agent.prompts import GENERAL_PROMPT
from app.agent.report_llm import BANNED, NUMBER
from app.core.config import get_settings

logger = logging.getLogger(__name__)

# [확인] 의도 분류와 같은 모델로 시작한다. 이 작업으로 다른 모델과 비교하지 않았다
GENERAL_MODEL = INTENT_MODEL
GENERAL_TIMEOUT_SECONDS = 10.0

GENERAL_NOTICE = (
    "일반적인 설명이라 내 상황과 다를 수 있어요. 계약이나 신청 전에는 공식 안내를 확인해 주세요."
)
# LLM이 쓰면 질문의 상황을 다르게 옮기거나 판단을 말할 수 있어 고정한다(ai#31)
LEGAL_TEXT = (
    "법에 맞는지, 꼭 따라야 하는지는 제가 판단하기 어려워요. "
    "계약서의 계약 기간과 특약을 확인하고, 대한법률구조공단이나 "
    "주택임대차분쟁조정위원회에 문의해 보세요."
)
TERM_TEXT = (
    "그 용어는 제가 정확히 설명해 드리기 어려운 법률 용어예요. "
    "국가법령정보센터나 대한법률구조공단에서 확인해 주세요."
)
# 근거가 필요한 수치가 아니라 이름에 들어 있는 숫자
NAMES_WITH_NUMBER = re.compile(r"정부24|1인\s*가구")


class GeneralKind(StrEnum):
    """사용자 말의 종류."""

    LEGAL_JUDGMENT = "LEGAL_JUDGMENT"
    UNKNOWN_LEGAL_TERM = "UNKNOWN_LEGAL_TERM"
    HOUSING_GENERAL = "HOUSING_GENERAL"
    LIVING_ISSUE = "LIVING_ISSUE"
    UNCLEAR = "UNCLEAR"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


# 여기 있는 종류는 LLM이 쓴 답을 쓰지 않는다
FIXED_TEXTS = {
    GeneralKind.LEGAL_JUDGMENT: LEGAL_TEXT,
    GeneralKind.UNKNOWN_LEGAL_TERM: TERM_TEXT,
}


class GeneralAnswer(BaseModel):
    """사용자 말의 종류와 답."""

    model_config = ConfigDict(extra="forbid")

    # 순서를 바꾸지 않는다. 종류를 먼저 정해야 그 종류의 규칙대로 답을 쓴다
    kind: GeneralKind
    answer: str = Field(description="사용자에게 보일 답")


# (질문, 최근 대화) → 종류와 답
GeneralLLM = Callable[[str, list[dict[str, Any]] | None], Awaitable[GeneralAnswer]]


def make_general_input(question: str, recent_messages: list[dict[str, Any]] | None) -> str:
    """LLM에 보낼 글. 첫 질문이면 지난 대화 없이 질문만 보낸다."""
    history = make_history(recent_messages)
    return f"[지난 대화]\n{history}\n\n[이번 말]\n{question}" if history else question


def check_general(result: GeneralAnswer, question: str) -> None:
    """쓸 수 없는 답이면 ValueError를 낸다. 문구에는 이유만 적고 답변 내용은 넣지 않는다.

    "두 달"처럼 한글로 쓴 수와 숫자 없는 틀린 설명은 찾지 못한다.
    """
    if result.kind in FIXED_TEXTS:
        return
    if not result.answer.strip():
        raise ValueError("EMPTY")
    if BANNED.search(result.answer):
        raise ValueError("BANNED_EXPRESSION")
    # 금액, 비율, 기한, 조항 번호를 모두 막는다
    answer = NAMES_WITH_NUMBER.sub("", result.answer)
    if set(NUMBER.findall(answer)) - set(NUMBER.findall(question)):
        raise ValueError("UNKNOWN_NUMBER")
    # 거주 중 문제는 지원 예정이라고 안내해야 한다(정책정의서 답변 범위)
    if result.kind == GeneralKind.LIVING_ISSUE and "예정" not in result.answer:
        raise ValueError("NO_PLANNED_NOTICE")


def compose_general(result: GeneralAnswer) -> str:
    """정해진 종류는 고정 문장으로 답하고, 일반 설명에는 고지를 붙인다."""
    if result.kind in FIXED_TEXTS:
        return FIXED_TEXTS[result.kind]
    answer = result.answer.strip()
    if result.kind == GeneralKind.HOUSING_GENERAL:
        return f"{answer}\n\n{GENERAL_NOTICE}"
    return answer


def make_general_llm(
    model: Runnable[Any, Any],
    timeout_seconds: float,
    before_call: Callable[[], Awaitable[None]] | None = None,
) -> GeneralLLM:
    async def call(
        question: str, recent_messages: list[dict[str, Any]] | None = None
    ) -> GeneralAnswer:
        # 집게가 말한 숫자는 넣지 않는다. 지난 판정이나 추천의 수치를 다시 말하지 않게 한다
        said = f"{user_words(recent_messages)}\n{question}"

        def check(result: GeneralAnswer) -> None:
            try:
                check_general(result, said)
            except ValueError as error:
                logger.warning("일반 답변을 쓰지 않음: %s", error)
                raise

        return await call_model(
            model,
            [
                ("system", GENERAL_PROMPT),
                ("human", make_general_input(question, recent_messages)),
            ],
            GeneralAnswer,
            model_name=GENERAL_MODEL,
            operation="answer_general",
            timeout_seconds=timeout_seconds,
            before_call=before_call,
            check=check,
        )

    return call


@lru_cache
def get_general_llm() -> GeneralLLM | None:
    """Gemini를 한 번만 만들어 다시 쓴다. 스위치가 꺼졌거나 키가 없으면 None(고정 안내)."""
    settings = IntentLLMSettings()
    if not get_settings().llm_on or not settings.google_api_key:
        return None
    model = ChatGoogleGenerativeAI(
        model=GENERAL_MODEL,
        api_key=settings.google_api_key,
        thinking_level="minimal",
        timeout=GENERAL_TIMEOUT_SECONDS,
        max_retries=0,  # 다시 부르지 않고 고정 안내를 쓴다
    )
    return make_general_llm(
        model.with_structured_output(GeneralAnswer, method="json_schema"),
        GENERAL_TIMEOUT_SECONDS,
        before_call=lambda: take_llm_call(settings.daily_call_limit),
    )
