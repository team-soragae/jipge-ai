"""대화 조건 → Tool 입력 테스트. 만든 입력을 실제 Tool의 입력 모델로 검사한다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_tool_inputs.py -v
"""

import re
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.agent.cards import build_policy_card
from app.agent.tool_inputs import (
    HOUSING_PATHS,
    POLICY_GROUPS,
    build_housing_input,
    build_notice_input,
    build_policy_input,
    find_missing_housing,
)
from app.tools.registry import get_tool

TODAY = date(2026, 12, 29)
POLICY_SPEC = Path(__file__).parents[2] / "docs/tools/policy_judge_eligibility.md"
ALONE = {
    "household": {"size": 1},
    "income": {"householdMonthlyKrw": 2_000_000, "healthInsuranceDependent": False},
}


def policy_request(conditions: dict[str, Any]) -> Any:
    tool_input, _ = build_policy_input(conditions, TODAY)
    return get_tool("policy_judge_eligibility").args_schema(**tool_input)


def test_policy_input_moves_values() -> None:
    """값은 그대로 옮긴다. False와 0도 "모름"이 되지 않는다. 다른 Tool의 조건은 넣지 않는다."""
    request = policy_request(
        {
            "asset": {"ownsHome": False, "carValueKrw": 0},
            "originHousehold": {"monthlyIncomeKrw": 5_000_000},
            "lease": {"sigunguCode": "11620", "monthlyRentKrw": 480_000},
            "budget": {"monthlyRentMaxKrw": 600_000},
        }
    )
    assert request.asset.owns_home is False
    assert request.asset.car_value_krw == 0
    assert request.asset.general_krw is None
    assert request.origin_household.monthly_income_krw == 5_000_000
    assert (request.lease.sigungu_code, request.lease.monthly_rent_krw) == ("11620", 480_000)
    assert request.execution_context.evaluation_date == TODAY


def test_policy_input_accepts_every_path_in_spec() -> None:
    """명세 4절에 있는 경로가 모두 입력 모델에 있다. 한쪽 이름만 바뀌면 실패한다."""
    paths = set(re.findall(r"\| `conditions\.(\w+)\.(\w+)` \|", POLICY_SPEC.read_text("utf-8")))
    assert {group for group, _ in paths} == set(POLICY_GROUPS)
    conditions: dict[str, Any] = {}
    for group, field in paths:
        conditions.setdefault(group, {})[field] = None
    policy_request(conditions)


@pytest.mark.anyio
@pytest.mark.parametrize("conditions", [{}, {"income": None, "lease": {}}, ALONE])
async def test_policy_tool_runs_with_partial_conditions(conditions: dict[str, Any]) -> None:
    """조건이 없거나 일부만 있어도 실제 Tool이 판정하고 카드가 만들어진다."""
    tool_input, _ = build_policy_input(conditions, TODAY)
    result = await get_tool("policy_judge_eligibility").ainvoke(tool_input)
    assert result.status == "NEED_MORE_INFO"
    assert build_policy_card(result.model_dump(mode="json"))["props"]["missingFields"]


def test_single_insured_is_filled_and_recorded() -> None:
    before = deepcopy(ALONE)
    tool_input, assumptions = build_policy_input(ALONE, TODAY)
    assert tool_input["income"]["insured_household_size"] == 1
    assert tool_input["income"]["insured_household_monthly_krw"] == 2_000_000
    assert [a["reason_code"] for a in assumptions] == ["ADAPTER_DERIVED_SINGLE_INSURED"]
    assert "2000000" not in str(assumptions)  # 소득 금액은 기록에 남기지 않는다
    assert before == ALONE  # 받은 조건은 고치지 않는다


@pytest.mark.parametrize(
    "income, size",
    [
        ({"healthInsuranceDependent": True}, 1),
        ({"healthInsuranceDependent": None}, 1),
        ({"healthInsuranceDependent": False}, 2),
        ({"healthInsuranceDependent": False, "insuredHouseholdSize": 3}, 1),
    ],
    ids=["피부양자", "모름", "2인-가구", "직접-말함"],
)
def test_single_insured_is_not_filled(income: dict[str, Any], size: int) -> None:
    conditions = {"household": {"size": size}, "income": income}
    tool_input, assumptions = build_policy_input(conditions, TODAY)
    assert assumptions == []
    assert tool_input["income"].get("insured_household_size") == income.get("insuredHouseholdSize")


# ---------------------------------------------------------------------------
# 지역추천
# ---------------------------------------------------------------------------
MONTHLY = {
    "work": {"address": "강남역"},
    "commute": {"maxMinutes": 40},
    "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
    "housing": {"rentTypes": ["MONTHLY"], "buildingTypes": ["OFFICETEL"], "areaBands": None},
    "preferences": ["SAFETY", "COMMUTE"],
}
HOUSING_SPEC = POLICY_SPEC.with_name("housing_recommend_regions.md")


def housing_request(conditions: dict[str, Any]) -> Any:
    tool_input, _ = build_housing_input(conditions, TODAY)
    return get_tool("housing_recommend_regions").args_schema(**tool_input)


def test_housing_input_moves_values() -> None:
    request = housing_request(MONTHLY)
    assert (request.work_address, request.max_commute_minutes) == ("강남역", 40)
    assert (request.max_deposit_krw, request.max_monthly_rent_krw) == (10_000_000, 600_000)
    assert (request.rent_types, request.building_types) == (["MONTHLY"], ["OFFICETEL"])
    assert request.priorities == ["SAFETY", "COMMUTE"]
    assert request.area_bands is None  # 기본값은 Tool이 정하고 기록한다
    assert request.execution_context.evaluation_date == TODAY


def test_housing_names_match_tool_and_spec() -> None:
    """입력 이름은 Tool 모델과, 명세에 적힌 경로는 우리 표와 같다."""
    fields = set(get_tool("housing_recommend_regions").args_schema.model_fields)
    assert fields == set(HOUSING_PATHS) | {"ranking_method", "execution_context"}
    in_spec = set(re.findall(r"`(conditions\.\w+\.\w+)`", HOUSING_SPEC.read_text("utf-8")))
    assert in_spec <= set(HOUSING_PATHS.values())


def test_housing_input_keeps_zero_and_drops_empty_list() -> None:
    conditions = {"budget": {"depositMaxKrw": 0}, "housing": {"areaBands": []}, "preferences": []}
    tool_input, _ = build_housing_input(conditions, TODAY)
    assert set(tool_input) == {"max_deposit_krw", "ranking_method", "execution_context"}


def test_housing_input_uses_first_three_priorities() -> None:
    chosen = ["PARK", "COST", "SAFETY", "COMMUTE"]
    assert housing_request({**MONTHLY, "preferences": chosen}).priorities == chosen[:3]


def test_rent_limit_means_monthly_rent() -> None:
    """월세 상한만 말하면 월세로 보고, 그렇게 본 것을 기록한다."""
    conditions = {"budget": {"monthlyRentMaxKrw": 600_000}}
    tool_input, assumptions = build_housing_input(conditions, TODAY)
    assert tool_input["rent_types"] == ["MONTHLY"]
    assert [a["reason_code"] for a in assumptions] == ["ADAPTER_DERIVED_MONTHLY_RENT"]


@pytest.mark.parametrize("rent_types", [["JEONSE"], ["JEONSE", "MONTHLY"]])
def test_chosen_rent_type_is_not_changed(rent_types: list[str]) -> None:
    conditions = {"budget": {"monthlyRentMaxKrw": 600_000}, "housing": {"rentTypes": rent_types}}
    tool_input, assumptions = build_housing_input(conditions, TODAY)
    assert (tool_input["rent_types"], assumptions) == (rent_types, [])


@pytest.mark.parametrize(
    "changes, missing",
    [
        ({}, []),
        ({"work": None}, ["conditions.work.address"]),
        ({"commute": {"maxMinutes": None}}, ["conditions.commute.maxMinutes"]),
        ({"budget": {"monthlyRentMaxKrw": 600_000}}, ["conditions.budget.depositMaxKrw"]),
        ({"budget": {"depositMaxKrw": 0, "monthlyRentMaxKrw": 600_000}}, []),
        ({"budget": {"depositMaxKrw": 10_000_000}}, ["conditions.budget.monthlyRentMaxKrw"]),
        ({"budget": {"depositMaxKrw": 10_000_000}, "housing": {"rentTypes": ["JEONSE"]}}, []),
        (
            {
                "budget": {"depositMaxKrw": 10_000_000},
                "housing": {"rentTypes": ["JEONSE", "MONTHLY"]},
            },
            ["conditions.budget.monthlyRentMaxKrw"],
        ),
        (
            {"budget": {"depositMaxKrw": 10_000_000}, "housing": None},
            ["conditions.housing.rentTypes"],
        ),
        ({"preferences": [], "housing": {"rentTypes": ["MONTHLY"]}}, []),
    ],
    ids=[
        "다-있음",
        "직장-없음",
        "통근-없음",
        "보증금-없음",
        "보증금-0원",
        "월세인데-상한-없음",
        "전세는-월세-상한-불필요",
        "둘-다인데-월세-상한-없음",
        "거래-유형-없음",
        "선택-조건은-없어도-됨",
    ],
)
def test_find_missing_housing(changes: dict[str, Any], missing: list[str]) -> None:
    conditions = {**MONTHLY, **changes}
    tool_input, _ = build_housing_input(conditions, TODAY)
    assert find_missing_housing(tool_input) == missing
    if not missing:
        housing_request(conditions)  # 빠진 게 없다고 했으면 실제 Tool이 받아야 한다


def test_find_missing_housing_with_nothing() -> None:
    """아무 조건도 없으면 늘 필요한 4개를 묻는 순서대로 돌려준다."""
    tool_input, _ = build_housing_input({}, TODAY)
    assert find_missing_housing(tool_input) == [
        "conditions.work.address",
        "conditions.commute.maxMinutes",
        "conditions.budget.depositMaxKrw",
        "conditions.housing.rentTypes",
    ]


@pytest.mark.parametrize(
    ("conditions", "codes"),
    [
        ({"region": {"sigunguCodes": ["11500"]}}, ["11500"]),
        ({"region": {"sigunguCodes": ["11500", "11440"]}}, ["11500", "11440"]),
        ({}, []),  # 구를 말하지 않으면 서울 전체
        ({"region": None}, []),
        ({"region": {"sigunguCodes": None}}, []),
    ],
)
def test_notice_input(conditions: dict[str, Any], codes: list[str]) -> None:
    """말한 구를 넘기고, 말하지 않았으면 빈 목록을 넘긴다. 실제 Tool이 받는 모양이어야 한다."""
    tool_input, assumptions = build_notice_input(conditions, TODAY)

    assert tool_input == {
        "operation": "LIST_NOTICES",
        "district_codes": codes,
        "execution_context": {"evaluation_date": TODAY},
    }
    assert assumptions == []
    get_tool("policy_search_notices").args_schema(**tool_input)


# ---------------------------------------------------------------------------
# 출생연도와 월세로 채우는 값
# ---------------------------------------------------------------------------
def test_birth_year_is_filled_and_recorded() -> None:
    conditions = {"person": {"birthYear": 1999}}
    tool_input, assumptions = build_policy_input(conditions, date(2027, 1, 2))
    assert tool_input["person"] == {"birth_date": date(1999, 12, 31)}
    assert [item["reason_code"] for item in assumptions] == ["ADAPTER_DERIVED_BIRTH_YEAR"]
    assert conditions == {"person": {"birthYear": 1999}}  # 받은 조건은 고치지 않는다


@pytest.mark.parametrize(
    ("person", "expected"),
    [
        ({"birthYear": 1997}, {}),  # 올해 만 30세가 된다. 생일을 물어야 한다
        ({"birthYear": 1997, "birthDate": "1997-03-05"}, {"birth_date": "1997-03-05"}),
    ],
)
def test_birth_date_is_not_guessed(person: dict[str, Any], expected: dict[str, Any]) -> None:
    tool_input, assumptions = build_policy_input({"person": person}, date(2027, 1, 2))
    assert (tool_input["person"], assumptions) == (expected, [])


@pytest.mark.anyio
@pytest.mark.parametrize("year", [y for y in range(1984, 2011) if y != 1997])
async def test_birthday_does_not_change_result(year: int) -> None:
    """올해 만 30세가 되는 해가 아니면 생일이 언제든 판정이 같다. 그래서 연도만 묻는다."""
    tool, results = get_tool("policy_judge_eligibility"), []
    for birth in (date(year, 1, 1), date(year, 12, 31)):
        tool_input, _ = build_policy_input({"person": {"birthDate": birth}}, date(2027, 1, 2))
        results.append((await tool.ainvoke(tool_input)).model_dump())
    assert results[0] == results[1]


@pytest.mark.parametrize(
    ("lease", "tenure"),
    [
        ({"monthlyRentKrw": 500_000}, "MONTHLY_RENT"),
        ({"monthlyRentKrw": 0}, None),
        ({"monthlyRentKrw": 500_000, "tenureType": "JEONSE"}, "JEONSE"),
    ],
)
def test_paying_rent_means_monthly_rent(lease: dict[str, Any], tenure: str | None) -> None:
    tool_input, _ = build_policy_input({"lease": lease}, date(2027, 1, 2))
    assert tool_input["lease"].get("tenure_type") == tenure
