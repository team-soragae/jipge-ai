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
from app.agent.tool_inputs import POLICY_GROUPS, build_policy_input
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
