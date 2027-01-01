"""가정 질문 처리 테스트. 정책 판정은 실제 Tool을 돌린다(외부 호출 없음). 값은 모두 합성이다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_what_if.py -v
"""

import json
from copy import deepcopy
from datetime import date
from typing import Any

import pytest

from app.agent.cards import build_policy_card
from app.agent.conditions import conditions_for_tool
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.tool_runner import run_tool
from app.agent.what_if import describe_what_if, find_supposed, to_what_if_card, treat_as_what_if

TODAY = date(2026, 12, 18)
TOOL = "policy_judge_eligibility"
INCOME = "conditions.income.householdMonthlyKrw"
RENT = "conditions.lease.monthlyRentKrw"
DISTRICT = "conditions.lease.sigunguCode"
# 혼자 살고 본인이 건강보험에 들어 있다. 건강보험 기준 소득은 따로 말하지 않았다
CONDITIONS: dict[str, Any] = {
    "person": {
        "birthDate": "1998-05-01",
        "livesWithParents": False,
        "maritalStatus": "NEVER_MARRIED",
        "hasChildren": False,
    },
    "household": {"size": 1},
    "income": {"householdMonthlyKrw": 2_000_000, "healthInsuranceDependent": False},
    "originHousehold": {
        "size": 3,
        "monthlyIncomeKrw": 5_000_000,
        "totalAssetsKrw": 300_000_000,
    },
    "asset": {
        "generalKrw": 15_000_000,
        "carValueKrw": 0,
        "depositLoanKrw": 0,
        "ownsHome": False,
        "ownsResidentialOfficetel": False,
    },
    "lease": {
        "sigunguCode": "11620",
        "tenureType": "MONTHLY_RENT",
        "isPublicRental": False,
        "depositKrw": 5_000_000,
        "monthlyRentKrw": 550_000,
        "maintenanceFeeKrw": 50_000,
        "coTenantCount": 1,
        "landlordRelation": "NONE",
        "contractHolder": "SELF",
    },
    "benefit": {
        "basicLivelihoodRecipient": False,
        "currentPrograms": [],
        "pastPrograms": [],
    },
}


def slot(scope: Scope, path: SlotPath, value: str, unit: Unit = Unit.NONE) -> SlotItem:
    period = Period.MONTH if path == SlotPath.INCOME_HOUSEHOLDMONTHLYKRW else Period.NONE
    return SlotItem(scope=scope, path=path, value=value, unit=unit, period=period)


def intent(*slots: SlotItem, task: TaskName = TaskName.SIMULATE_ELIGIBILITY) -> Intent:
    return Intent(task=task, slots=list(slots))


# ---------------------------------------------------------------------------
# 가정한 조건 고르기
# ---------------------------------------------------------------------------
def test_find_supposed_takes_only_hypothetical_judging_conditions() -> None:
    found = find_supposed(
        intent(
            slot(Scope.CONDITIONS, SlotPath.INCOME_HOUSEHOLDMONTHLYKRW, "210", Unit.MANWON),
            slot(Scope.WHAT_IF, SlotPath.INCOME_HOUSEHOLDMONTHLYKRW, "260", Unit.MANWON),
            slot(Scope.WHAT_IF, SlotPath.COMMUTE_MAXMINUTES, "30", Unit.MINUTES),
        )
    )
    assert found == {INCOME: 2_600_000}


def test_false_is_a_supposed_value() -> None:
    found = find_supposed(intent(slot(Scope.WHAT_IF, SlotPath.ASSET_OWNSHOME, "false")))
    assert found == {"conditions.asset.ownsHome": False}


def test_moving_district_is_read_as_current_home() -> None:
    moving = slot(Scope.WHAT_IF, SlotPath.REGION_SIGUNGUCODES, "송파구")
    other = slot(Scope.WHAT_IF, SlotPath.REGION_SIGUNGUCODES, "마포구")
    home = slot(Scope.WHAT_IF, SlotPath.LEASE_SIGUNGUCODE, "관악구")
    assert find_supposed(intent(moving)) == {DISTRICT: "11710"}
    assert find_supposed(intent(moving, other)) == {}  # 어느 구인지 알 수 없다
    assert find_supposed(intent(moving, home)) == {DISTRICT: "11620"}


@pytest.mark.parametrize(
    "scope, task, expected",
    [
        (Scope.WHAT_IF, TaskName.JUDGE_ELIGIBILITY, TaskName.SIMULATE_ELIGIBILITY),
        (Scope.CONDITIONS, TaskName.JUDGE_ELIGIBILITY, TaskName.JUDGE_ELIGIBILITY),
        (Scope.WHAT_IF, TaskName.FIND_NOTICES, TaskName.FIND_NOTICES),
    ],
)
def test_judging_with_supposed_value_is_what_if(scope, task, expected) -> None:
    rent = slot(scope, SlotPath.LEASE_MONTHLYRENTKRW, "65", Unit.MANWON)
    assert treat_as_what_if(intent(rent, task=task)).task == expected


def test_spoken_real_condition_is_compared_but_not_saved() -> None:
    state = {"conditions": deepcopy(CONDITIONS)}
    spoken = intent(slot(Scope.CONDITIONS, SlotPath.LEASE_MONTHLYRENTKRW, "60", Unit.MANWON))
    assert conditions_for_tool(state, spoken)["lease"]["monthlyRentKrw"] == 600_000
    assert state == {"conditions": CONDITIONS}


# ---------------------------------------------------------------------------
# 다시 판정하고 카드·문장 만들기
# ---------------------------------------------------------------------------
def statuses(result: dict[str, Any]) -> dict[str, str]:
    return {p["policy_id"]: p["eligibility_status"] for p in result["data"]["policies"]}


@pytest.mark.anyio
async def test_supposed_income_equals_really_having_that_income() -> None:
    """가정 결과는 실제로 그 소득일 때의 결과와 같다. 건강보험 기준 소득도 함께 바뀌어야 한다."""
    supposed = await run_tool(TOOL, CONDITIONS, TODAY, {INCOME: 9_000_000})
    real = deepcopy(CONDITIONS)
    real["income"]["householdMonthlyKrw"] = 9_000_000
    expected = await run_tool(TOOL, real, TODAY)

    assert statuses(supposed.result) == statuses(expected.result)
    before = await run_tool(TOOL, CONDITIONS, TODAY)
    assert set(statuses(before.result).values()) == {"ELIGIBLE"}
    assert set(statuses(supposed.result).values()) == {"INELIGIBLE"}


@pytest.mark.anyio
async def test_income_amount_is_not_saved_or_shown() -> None:
    supposed = {INCOME: 9_876_543, RENT: 650_000}
    run = await run_tool(TOOL, CONDITIONS, TODAY, supposed)
    card = to_what_if_card(build_policy_card(run.result), supposed)

    assert run.saved_input["overrides"] == {RENT: 650_000}
    shown = json.dumps([run.saved_input, run.result, card, describe_what_if(run.result)])
    assert "9876543" not in shown.replace(",", "")
    assert card["type"] == "WhatIfResultCard"
    assert card["props"]["assumptions"] == [
        {"path": INCOME, "label": "월 소득(세전)", "valueText": "가정한 값"},
        {"path": RENT, "label": "지금 집 월세(관리비 제외)", "valueText": "65만 원"},
    ]
    assert card["fallbackText"].startswith("가정 결과(월 소득(세전), 지금 집 월세(관리비 제외)")


@pytest.mark.anyio
async def test_answer_tells_what_changed() -> None:
    changed = await run_tool(TOOL, CONDITIONS, TODAY, {INCOME: 9_000_000})
    same = await run_tool(TOOL, CONDITIONS, TODAY, {RENT: 550_000})
    unknown = await run_tool(TOOL, {}, TODAY, {RENT: 550_000})

    assert "자격 충족 가능 → 자격 미충족" in describe_what_if(changed.result)
    assert describe_what_if(same.result).startswith("가정한 조건으로 다시 확인해도 결과가 같아요.")
    # 판정하지 못한 것을 "결과가 같아요"라고 말하지 않는다
    assert "확인하지 못했어요" in describe_what_if(unknown.result)
    assert "같아요" not in describe_what_if(unknown.result)
