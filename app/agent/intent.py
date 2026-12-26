"""키워드 의도 분류 (M1 임시). (Part: 에이전트 / 담당: 소민)

사용자 문장에 든 키워드로 Agent Task를 고른다. LLM을 쓰지 않는다.
M1 이후 LLM 분석 노드(Intent, ai#23)로 바꾸면 이 파일은 지운다.
"""

from enum import StrEnum


class TaskName(StrEnum):
    """Agent Task 이름. 값은 UPPER_SNAKE_CASE (공통 계약 2.1절, docs/agent/task-catalog.md)."""

    RECOMMEND_REGIONS = "RECOMMEND_REGIONS"
    JUDGE_ELIGIBILITY = "JUDGE_ELIGIBILITY"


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
