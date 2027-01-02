"""
의도 분류와 조건 변환 테스트. LLM은 가짜 함수로 대신한다. Valkey·서버 없이 돈다.
실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_intent.py -v
"""

from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.intent import (
    Intent,
    Period,
    Scope,
    SlotItem,
    SlotPath,
    TaskName,
    Unit,
    classify_task,
    collect_slots,
    convert_slot,
    extract_intent,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("관악구 근처 살기 좋은 동네 추천해줘", TaskName.RECOMMEND_REGIONS),
        ("청년월세 지원 받을 수 있어?", TaskName.JUDGE_ELIGIBILITY),
        # 띄어쓰기가 달라도 같은 키워드로 본다
        ("월세 지원 받을 수 있어?", TaskName.JUDGE_ELIGIBILITY),
        # "월세"는 두 Task에 다 나온다. 정책 키워드가 없으면 지역추천
        ("월세 싼 동네 알려줘", TaskName.RECOMMEND_REGIONS),
        # "추천"은 지역 키워드지만, 정책 키워드를 먼저 검사한다
        ("청년 정책 추천해줘", TaskName.JUDGE_ELIGIBILITY),
        ("오늘 날씨 어때?", None),
    ],
)
def test_classify_task(text: str, expected: TaskName | None) -> None:
    assert classify_task(text) == expected


async def fake_llm(text: str) -> Intent:
    """성공하는 가짜 LLM. TEXT의 키워드 분류와 다른 답을 준다."""
    return Intent(task=TaskName.FIND_NOTICES, slots=[])


async def broken_llm(text: str) -> Intent:
    """실패하는 가짜 LLM. 오류 메시지에 사용자 문장이 들어 있는 경우를 흉내 낸다."""
    raise RuntimeError(f"LLM 장애: {text}")


TEXT = "동네 추천해줘"  # 키워드로는 RECOMMEND_REGIONS


@pytest.mark.anyio
async def test_extract_intent_uses_llm_result() -> None:
    """LLM이 성공하면 키워드가 아니라 LLM 결과를 쓴다."""
    intent = await extract_intent(TEXT, fake_llm)
    assert intent.task == TaskName.FIND_NOTICES


@pytest.mark.anyio
async def test_extract_intent_keeps_llm_null() -> None:
    """LLM이 "해당 없음"으로 고르면 실패가 아니다. 키워드로 다시 분류하지 않는다."""

    async def null_llm(text: str) -> Intent:
        return Intent(task=None, slots=[])

    intent = await extract_intent(TEXT, null_llm)
    assert intent.task is None


@pytest.mark.anyio
async def test_extract_intent_falls_back_to_keywords(caplog: pytest.LogCaptureFixture) -> None:
    """LLM이 실패하면 키워드로 분류한다. 로그에는 예외 종류만 남기고 사용자 문장은 남기지 않는다."""
    intent = await extract_intent(TEXT, broken_llm)
    assert intent.task == TaskName.RECOMMEND_REGIONS
    assert "RuntimeError" in caplog.text
    assert TEXT not in caplog.text


@pytest.mark.anyio
async def test_extract_intent_without_llm() -> None:
    """LLM이 없으면 키워드로 분류한다."""
    intent = await extract_intent(TEXT, None)
    assert intent.task == TaskName.RECOMMEND_REGIONS


@pytest.mark.parametrize(
    "answer",
    [
        {},  # 키를 빼먹음
        {"task": None},  # 조건 목록을 빼먹음
        {"task": "BUY_HOUSE", "slots": []},  # 없는 Task
        {"task": None, "slots": [], "reason": "모름"},  # 모르는 키
        {"task": None, "slots": [{"path": "work.address", "value": "강남역"}]},  # 조건이 덜 채워짐
    ],
)
def test_intent_rejects_wrong_shape(answer: dict[str, Any]) -> None:
    """형식이 틀린 LLM 답은 통과시키지 않는다. 그래야 폴백이 동작한다."""
    with pytest.raises(ValidationError):
        Intent.model_validate(answer)


# ---------------------------------------------------------------------------
# 조건 변환
# ---------------------------------------------------------------------------


def slot(
    path: str, value: str, unit: str = "NONE", period: str = "NONE", scope: str = "conditions"
) -> SlotItem:
    return SlotItem(
        scope=Scope(scope), path=SlotPath(path), value=value, unit=Unit(unit), period=Period(period)
    )


@pytest.mark.parametrize(
    "item, expected",
    [
        (slot("budget.monthlyRentMaxKrw", "55", "MANWON"), 550_000),
        (slot("budget.depositMaxKrw", "10,000,000", "WON"), 10_000_000),
        (slot("income.householdMonthlyKrw", "3,600", "MANWON", "YEAR"), 3_000_000),
        (slot("commute.maxMinutes", "1.5", "HOURS"), 90),
        (slot("region.sigunguCodes", "관악"), "11620"),
        (slot("lease.sigunguCode", "송파구"), "11710"),
        (slot("asset.ownsHome", "false"), False),
        (slot("housing.rentTypes", "JEONSE"), "JEONSE"),
        (slot("work.address", " 성수역 "), "성수역"),
        (slot("person.birthYear", "1999"), 1999),
        (slot("person.birthYear", "99년생"), 1999),
        (slot("person.birthYear", "03"), 2003),
        (slot("person.birthDate", "1999-03-05"), "1999-03-05"),
        (slot("person.livesWithParents", "false"), False),
        (slot("household.size", "2명"), 2),
        (slot("lease.tenureType", "MONTHLY"), "MONTHLY_RENT"),
        # 바꿀 수 없으면 None
        (slot("region.sigunguCodes", "서울"), None),
        (slot("lease.depositKrw", ""), None),
        (slot("budget.depositMaxKrw", "-100", "MANWON"), None),
        (slot("budget.depositMaxKrw", "nan", "MANWON"), None),
        (slot("housing.rentTypes", "월세"), None),
        (slot("preferences", "QUIET"), None),
        (slot("person.birthYear", "28살"), None),
        (slot("person.birthDate", "1999-02-30"), None),
        (slot("household.size", "0"), None),
        (slot("work.address", " "), None),
    ],
)
def test_convert_slot(item: SlotItem, expected: Any) -> None:
    assert convert_slot(item) == expected


def test_collect_slots_separates_scope() -> None:
    """지금 사실과 가정은 섞이지 않는다."""
    items = [
        slot("lease.monthlyRentKrw", "55", "MANWON"),
        slot("lease.monthlyRentKrw", "65", "MANWON", scope="whatIf"),
    ]
    assert collect_slots(items, Scope.CONDITIONS) == {"lease.monthlyRentKrw": 550_000}
    assert collect_slots(items, Scope.WHAT_IF) == {"lease.monthlyRentKrw": 650_000}


def test_collect_slots_keeps_list_order_without_duplicates() -> None:
    """목록 조건은 말한 순서대로 모은다. preferences는 순서가 우선순위다."""
    items = [slot("preferences", value) for value in ("SAFETY", "COST", "SAFETY")]
    assert collect_slots(items, Scope.CONDITIONS) == {"preferences": ["SAFETY", "COST"]}


def test_collect_slots_drops_unclear_values(caplog: pytest.LogCaptureFixture) -> None:
    """바꿀 수 없거나 값이 엇갈리는 조건은 뺀다. 나머지는 살리고, 값은 로그에 남기지 않는다."""
    caplog.set_level("INFO")
    items = [
        slot("region.sigunguCodes", "서울"),
        slot("lease.monthlyRentKrw", "60", "MANWON"),
        slot("lease.monthlyRentKrw", "52", "MANWON"),
        slot("asset.ownsHome", "false"),
    ]
    assert collect_slots(items, Scope.CONDITIONS) == {"asset.ownsHome": False}
    assert "region.sigunguCodes" in caplog.text
    assert "서울" not in caplog.text
    assert "520000" not in caplog.text
