"""부족한 조건에 답했을 때 작업을 이어 가는 규칙 테스트.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_pending.py -v
"""

import pytest

from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.pending import make_pending, resume_task

REGION, POLICY = TaskName.RECOMMEND_REGIONS, TaskName.JUDGE_ELIGIBILITY
COMMUTE, DEPOSIT = "conditions.commute.maxMinutes", "conditions.budget.depositMaxKrw"
RENT, RENT_TYPES = "conditions.budget.monthlyRentMaxKrw", "conditions.housing.rentTypes"


def commute(value: str = "30", scope: Scope = Scope.CONDITIONS) -> SlotItem:
    return SlotItem(
        scope=scope,
        path=SlotPath.COMMUTE_MAXMINUTES,
        value=value,
        unit=Unit.MINUTES,
        period=Period.NONE,
    )


def test_make_pending() -> None:
    assert make_pending(REGION, [COMMUTE]) == {"task": "RECOMMEND_REGIONS", "paths": [COMMUTE]}


def test_make_pending_accepts_rent_limit_as_rent_type_answer() -> None:
    """거래 유형을 물으면 월세 상한도 답으로 받는다. 받은 목록은 고치지 않는다."""
    missing = [RENT_TYPES]
    assert make_pending(REGION, missing)["paths"] == [RENT_TYPES, RENT]
    assert missing == [RENT_TYPES]


@pytest.mark.parametrize(
    "task, slots, asked, expected",
    [
        (None, [commute()], [COMMUTE, DEPOSIT], REGION),
        (None, [commute()], [DEPOSIT], None),
        (None, [commute(scope=Scope.WHAT_IF)], [COMMUTE], None),
        (None, [commute("적당히")], [COMMUTE], None),
        (None, [], [COMMUTE], None),
        (POLICY, [commute()], [COMMUTE], POLICY),
    ],
    ids=["하나만-답함", "묻지-않은-조건", "가정", "못-바꾸는-값", "조건-없음", "다른-작업"],
)
def test_resume_task(
    task: TaskName | None, slots: list[SlotItem], asked: list[str], expected: TaskName | None
) -> None:
    intent = Intent(task=task, slots=slots)
    resumed = resume_task(intent, make_pending(REGION, asked))
    assert resumed == Intent(task=expected, slots=slots)


def test_resume_task_without_pending() -> None:
    intent = Intent(task=None, slots=[commute()])
    assert resume_task(intent, None) == intent
