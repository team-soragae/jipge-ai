"""부족한 조건에 답했을 때 작업을 이어 가는 규칙 테스트.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_pending.py -v
"""

import pytest

from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.pending import (
    make_offer,
    make_pending,
    read_as_current_home,
    resume_task,
    says_no,
    says_yes,
)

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
    resumed = resume_task(intent, make_pending(REGION, asked), "30분")
    assert resumed == Intent(task=expected, slots=slots)


def test_resume_task_without_pending() -> None:
    intent = Intent(task=None, slots=[commute()])
    assert resume_task(intent, None, "응") == intent


@pytest.mark.parametrize(
    "text",
    ["응", "네!", "넵", "ㅇㅇ", "네 찾아줘", "응, 알려줘", "찾아주세요", "좋아요", "네 부탁드려요"],
)
def test_yes_runs_offered_task(text: str) -> None:
    assert says_yes(text) and not says_no(text)
    resumed = resume_task(Intent(task=None, slots=[]), make_offer(POLICY), text)
    assert resumed.task == POLICY


@pytest.mark.parametrize(
    "text", ["", "?", "응 근데 월세는 얼마야?", "네이버", "어디", "아니요", "예산"]
)
def test_other_words_are_not_yes(text: str) -> None:
    assert not says_yes(text)
    assert resume_task(Intent(task=None, slots=[]), make_offer(POLICY), text).task is None


@pytest.mark.parametrize("text", ["아니", "아니요.", "아뇨", "괜찮아요", "됐어"])
def test_no(text: str) -> None:
    assert says_no(text) and not says_yes(text)


def test_yes_does_not_answer_missing_condition() -> None:
    """조건을 물었는데 "응"이라고만 하면 작업을 이어 가지 않는다."""
    intent = Intent(task=None, slots=[])
    assert resume_task(intent, make_pending(REGION, [COMMUTE]), "응").task is None


# ---------------------------------------------------------------------------
# 지금 집을 물었는데 찾는 집으로 읽힌 답
# ---------------------------------------------------------------------------
HOME_DEPOSIT = "conditions.lease.depositKrw"


def money(path: SlotPath, value: str) -> SlotItem:
    return SlotItem(
        scope=Scope.CONDITIONS, path=path, value=value, unit=Unit.MANWON, period=Period.NONE
    )


SEARCHED = Intent(
    task=REGION,
    slots=[
        money(SlotPath.BUDGET_DEPOSITMAXKRW, "1000"),
        money(SlotPath.BUDGET_MONTHLYRENTMAXKRW, "50"),
    ],
)


@pytest.mark.parametrize(
    "text",
    ["1000에 50", "1000/50", "1,000만원에 50만원이야", "보증금 1000 월세 50", "관악구 1000에 50"],
)
def test_short_answer_is_current_home(text: str) -> None:
    read = read_as_current_home(SEARCHED, make_pending(POLICY, [HOME_DEPOSIT]), text)
    assert read.task == POLICY
    assert [slot.path for slot in read.slots] == ["lease.depositKrw", "lease.monthlyRentKrw"]


@pytest.mark.parametrize(
    "text", ["1000에 50으로 동네 추천해줘", "월세 50 이하로 찾아줘", "1000에 50인 집 구하고 싶어"]
)
def test_search_request_is_not_current_home(text: str) -> None:
    pending = make_pending(POLICY, [HOME_DEPOSIT])
    assert read_as_current_home(SEARCHED, pending, text) == SEARCHED


@pytest.mark.parametrize(
    "pending",
    [None, make_pending(REGION, [DEPOSIT]), make_pending(POLICY, ["conditions.asset.ownsHome"])],
    ids=["질문-없음", "지역추천-질문", "지금-집을-묻지-않음"],
)
def test_keeps_search_when_home_was_not_asked(pending: dict | None) -> None:
    assert read_as_current_home(SEARCHED, pending, "1000에 50") == SEARCHED
