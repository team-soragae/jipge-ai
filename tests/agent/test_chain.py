"""함께 요청한 작업을 잇는 규칙 테스트."""

import pytest

from app.agent.chain import (
    TASK_GUIDES,
    choose_districts,
    explain_not_done,
    order_tasks,
    wants_region_notices,
)
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit

REGION, NOTICE, POLICY = (
    TaskName.RECOMMEND_REGIONS,
    TaskName.FIND_NOTICES,
    TaskName.JUDGE_ELIGIBILITY,
)


@pytest.mark.parametrize(
    "task, extra, expected",
    [
        (REGION, [NOTICE], (REGION, [NOTICE])),
        (NOTICE, [REGION], (REGION, [NOTICE])),  # 공고를 먼저 말해도 추천이 먼저다
        (POLICY, [NOTICE, REGION], (REGION, [POLICY, NOTICE])),
        (POLICY, [NOTICE], (POLICY, [NOTICE])),
        (REGION, [REGION], (REGION, [])),  # 겹친 작업
        (None, [NOTICE], (NOTICE, [])),
        (None, [], (None, [])),
    ],
)
def test_order_tasks(task, extra, expected) -> None:
    ordered = order_tasks(Intent(task=task, extra_tasks=extra, slots=[]))
    assert (ordered.task, ordered.extra_tasks) == expected


def test_districts_come_from_regions_once_in_order() -> None:
    regions = [{"sigungu_code": code} for code in ("11650", "11620", "11650")]
    assert choose_districts(Intent(task=REGION, slots=[]), regions) == ["11650", "11620"]


def test_spoken_district_is_used_first() -> None:
    slot = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.REGION_SIGUNGUCODES,
        value="마포구",
        unit=Unit.NONE,
        period=Period.NONE,
    )
    intent = Intent(task=REGION, extra_tasks=[NOTICE], slots=[slot])
    assert choose_districts(intent, [{"sigungu_code": "11650"}]) == ["11440"]


def test_explain_not_done_skips_linked_notices() -> None:
    """잇는 공고는 따로 안내한다. 잇지 않는 작업만 하지 않았다고 알린다."""
    linked = Intent(task=REGION, extra_tasks=[NOTICE], slots=[])
    assert wants_region_notices(linked)
    assert explain_not_done(linked) is None

    left = explain_not_done(Intent(task=REGION, extra_tasks=[NOTICE, POLICY], slots=[]))
    assert left is not None
    assert "지원정책 자격 확인" in left
    assert "공고 찾기" not in left
    assert "공고 찾기" in (
        explain_not_done(Intent(task=POLICY, extra_tasks=[NOTICE], slots=[])) or ""
    )


def test_every_task_has_guide() -> None:
    assert set(TASK_GUIDES) == set(TaskName)
