"""의도 분류. (Part: 에이전트 / 담당: 소민)

사용자 문장에서 Agent Task를 고른다. LLM을 쓰고, LLM이 없거나 실패하면 키워드로 분류한다.
LLM 함수는 밖에서 받는다. 제공사가 바뀌어도 이 파일은 그대로다(ai#23).
"""

import logging
from collections.abc import Awaitable, Callable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)


# 값은 UPPER_SNAKE_CASE (공통 계약 2.1절, docs/agent/task-catalog.md)
# 독스트링은 JSON 스키마에 들어가 LLM도 읽는다. 개발자용 설명은 주석에 쓴다
class TaskName(StrEnum):
    """사용자가 원하는 작업의 종류."""

    RECOMMEND_REGIONS = "RECOMMEND_REGIONS"
    JUDGE_ELIGIBILITY = "JUDGE_ELIGIBILITY"
    SIMULATE_ELIGIBILITY = "SIMULATE_ELIGIBILITY"
    FIND_NOTICES = "FIND_NOTICES"
    SEARCH_NOTICE_TEXT = "SEARCH_NOTICE_TEXT"
    START_RISK_ANALYSIS = "START_RISK_ANALYSIS"
    ASK_RISK_REPORT = "ASK_RISK_REPORT"


class Intent(BaseModel):
    """사용자 문장의 의도."""

    model_config = ConfigDict(extra="forbid")

    # 기본값을 주지 않는다. LLM이 키를 빼먹은 실패를 "해당 없음"으로 오해하지 않기 위해서다
    task: TaskName | None = Field(
        description="사용자가 원하는 작업. 목록의 어느 작업에도 해당하지 않으면 null"
    )


# 문장을 받아 await하면 Intent가 나오는 함수
IntentLLM = Callable[[str], Awaitable[Intent]]


# 앞에서부터 검사해 처음 걸린 Task를 고른다. "월세"처럼 두 Task에 다 나오는 말이 있어
# 더 구체적인 정책 키워드를 먼저 둔다. 키워드는 띄어쓰기 없이 적는다.
TASK_KEYWORDS: list[tuple[TaskName, tuple[str, ...]]] = [
    (
        TaskName.JUDGE_ELIGIBILITY,
        ("월세지원", "청년월세", "지원금", "자격", "받을수", "혜택", "정책", "신청"),
    ),
    (
        TaskName.RECOMMEND_REGIONS,
        ("동네", "지역", "추천", "어디", "살기", "출퇴근", "통근"),
    ),
]


def classify_task(text: str) -> TaskName | None:
    """문장의 키워드로 Task를 고른다. 맞는 Task가 없으면 None."""
    normalized = text.replace(" ", "")
    for task, keywords in TASK_KEYWORDS:
        if any(keyword in normalized for keyword in keywords):
            return task
    return None


async def extract_intent(text: str, llm: IntentLLM | None) -> Intent:
    """LLM으로 의도를 고른다. LLM이 없거나 실패하면 키워드로 분류한다."""
    if llm is None:
        return Intent(task=classify_task(text))
    try:
        return await llm(text)
    # 네트워크 오류·시간 초과·응답 검증 실패를 모두 키워드로 대신하므로 넓게 잡는다
    except Exception as exc:
        # 예외 종류만 남긴다. 메시지에는 사용자 문장이 들어갈 수 있다(common.md 6절)
        logger.warning("의도 분석 LLM 실패, 키워드로 분류: %s", type(exc).__name__)
        return Intent(task=classify_task(text))
