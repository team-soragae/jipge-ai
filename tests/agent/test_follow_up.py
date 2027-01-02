"""앞 지역추천에 이어 가는 규칙 테스트.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_follow_up.py -v
"""

from typing import Any

import pytest

from app.agent.follow_up import (
    ask_if_change,
    continue_region,
    follows_region_card,
    repeats_notice_card,
)
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit

REAL, WHAT_IF = Scope.CONDITIONS, Scope.WHAT_IF


def commute(scope: Scope = REAL) -> SlotItem:
    return SlotItem(
        scope=scope,
        path=SlotPath.COMMUTE_MAXMINUTES,
        value="20",
        unit=Unit.MINUTES,
        period=Period.NONE,
    )


def rent_type() -> SlotItem:
    return SlotItem(
        scope=REAL,
        path=SlotPath.HOUSING_RENTTYPES,
        value="JEONSE",
        unit=Unit.NONE,
        period=Period.NONE,
    )


def answer_with(*types: str) -> dict[str, Any]:
    return {"role": "ASSISTANT", "components": [{"type": t} for t in types]}


REGION, POLICY = "RegionRecommendationCard", "PolicyResultCard"


@pytest.mark.parametrize(
    "messages, expected",
    [
        (None, False),
        ([], False),
        ([answer_with()], False),
        ([answer_with(REGION)], True),
        ([answer_with(REGION), {"role": "USER", "components": []}, answer_with()], True),
        ([answer_with(REGION), answer_with(POLICY)], False),
    ],
    ids=["없음", "첫-턴", "카드-없음", "추천", "추천-뒤-문장만", "추천-뒤-정책"],
)
def test_follows_region_card(messages: list[dict[str, Any]] | None, expected: bool) -> None:
    assert follows_region_card(messages) is expected


@pytest.mark.parametrize(
    "task, slots, expected",
    [
        (None, [commute()], TaskName.RECOMMEND_REGIONS),
        (None, [], None),
        # "내일 전세 계약하는데 등기부에서 뭘 봐야 해?"
        (None, [rent_type()], None),
        (TaskName.JUDGE_ELIGIBILITY, [commute()], TaskName.JUDGE_ELIGIBILITY),
    ],
    ids=["조건만", "조건-없음", "거래유형만", "다른-작업"],
)
def test_continue_region(
    task: TaskName | None, slots: list[SlotItem], expected: TaskName | None
) -> None:
    assert continue_region(Intent(task=task, slots=slots)).task == expected


def test_region_card_sent_with_notices_is_followed() -> None:
    """추천과 공고 카드를 함께 보낸 뒤에도 "월세는 50으로"를 추천으로 이어 간다."""
    both = [{"type": "RegionRecommendationCard"}, {"type": "NoticeListCard"}]
    assert follows_region_card([{"role": "ASSISTANT", "components": both}])


@pytest.mark.parametrize(
    "text, task, slot, asks",
    [
        ("통근 20분으로 바꾸면?", None, commute(), True),
        ("통근 20분으로 바꾸면?", None, commute(WHAT_IF), True),
        ("통근 20분으로 바꾸면?", TaskName.SIMULATE_ELIGIBILITY, commute(WHAT_IF), True),
        ("통근 20분으로 바꾸면?", TaskName.RECOMMEND_REGIONS, commute(), True),
        ("통근 20분!", None, commute(), False),
        ("통근 20분으로 바꾸면 지원금 받을 수 있어?", None, commute(WHAT_IF), False),
        ("통근 20분으로 바꾸면?", TaskName.FIND_NOTICES, commute(), False),
    ],
)
def test_ask_if_change(text: str, task: TaskName | None, slot: SlotItem, asks: bool) -> None:
    question = ask_if_change(text, Intent(task=task, slots=[slot]))
    assert (question is not None) == asks
    if question:
        assert "통근 20분 이내 조건으로 지역 추천해줘" in question


def notice_card(count: int = 2, text: str = "공고 2건") -> dict[str, Any]:
    return {
        "type": "NoticeListCard",
        "props": {"notices": [{}] * count},
        "fallbackText": text,
    }


@pytest.mark.parametrize(
    ("before", "card", "expected"),
    [
        ([notice_card()], notice_card(), True),
        ([notice_card(text="공고 1건")], notice_card(), False),  # 다른 공고
        ([notice_card(), {"type": REGION}], notice_card(), False),  # 바로 앞 카드가 아니다
        ([], notice_card(), False),
        # 공고가 없으면 "찾지 못했어요"라고 말해야 한다
        ([notice_card(0)], notice_card(0), False),
        # 요약에는 3건까지만 적는다. 더 많으면 같은지 알 수 없다
        ([notice_card(4)], notice_card(4), False),
    ],
)
def test_repeats_notice_card(
    before: list[dict[str, Any]], card: dict[str, Any], expected: bool
) -> None:
    messages = [{"role": "ASSISTANT", "components": before}]
    assert repeats_notice_card(messages, card) is expected
