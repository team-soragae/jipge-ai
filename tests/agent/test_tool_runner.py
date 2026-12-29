"""Tool 실행과 결과 정리 테스트. 지역추천은 DB가 필요해 가짜 Tool로 바꾼다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_tool_runner.py -v
"""

import json
import traceback
from datetime import date
from typing import Any

import pytest

from app.agent import tool_runner
from app.agent.cards import build_policy_card, build_region_card
from app.agent.tool_runner import InvalidConditionError, run_tool
from app.core.exceptions import DomainError
from app.schemas.tool_result import ToolResult
from app.tools.mock_results import load_mock_result
from app.tools.registry import get_tool

TODAY = date(2026, 12, 29)
HOUSING = {
    "work": {"address": "강남역"},
    "commute": {"maxMinutes": 40},
    "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
}


class FakeTool:
    def __init__(self, error: Exception | None = None) -> None:
        self.args_schema = get_tool("housing_recommend_regions").args_schema
        self.inputs: list[dict[str, Any]] = []
        self.error = error

    async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
        self.inputs.append(tool_input)
        if self.error:
            raise self.error
        return ToolResult[Any](**load_mock_result("housing_recommend_regions"))


@pytest.fixture
def housing_tool(monkeypatch: pytest.MonkeyPatch) -> FakeTool:
    tool = FakeTool()
    monkeypatch.setattr(tool_runner, "get_tool", lambda name: tool)
    return tool


@pytest.mark.anyio
async def test_housing_runs_with_conditions(housing_tool: FakeTool) -> None:
    run = await run_tool("housing_recommend_regions", HOUSING, TODAY)
    assert run.called
    assert housing_tool.inputs[0]["work_address"] == "강남역"
    assert "ADAPTER_DERIVED_MONTHLY_RENT" in [a["reason_code"] for a in run.result["assumptions"]]
    assert build_region_card(run.result)["type"] == "RegionRecommendationCard"
    assert run.saved_input["max_deposit_krw"] == 10_000_000
    assert run.saved_input["execution_context"] == {"evaluation_date": "2026-12-29"}


@pytest.mark.anyio
async def test_housing_is_not_called_without_required(housing_tool: FakeTool) -> None:
    run = await run_tool("housing_recommend_regions", {}, TODAY)
    assert (run.called, housing_tool.inputs) == (False, [])
    assert (run.result["status"], run.result["data"]) == ("NEED_MORE_INFO", None)
    assert [f["reason_code"] for f in run.result["missing_fields"]] == [
        "HOUSING_WORK_ADDRESS_REQUIRED",
        "HOUSING_COMMUTE_REQUIRED",
        "HOUSING_DEPOSIT_REQUIRED",
        "HOUSING_RENT_TYPE_REQUIRED",
    ]


@pytest.mark.anyio
async def test_housing_is_not_called_without_rent_limit(housing_tool: FakeTool) -> None:
    conditions = {
        **HOUSING,
        "budget": {"depositMaxKrw": 10_000_000},
        "housing": {"rentTypes": ["MONTHLY"]},
    }
    run = await run_tool("housing_recommend_regions", conditions, TODAY)
    assert (run.called, housing_tool.inputs) == (False, [])
    assert [f["reason_code"] for f in run.result["missing_fields"]] == [
        "HOUSING_MONTHLY_RENT_REQUIRED"
    ]


@pytest.mark.anyio
async def test_tool_error_is_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tool이 실패하면 예외가 그대로 나온다. 빈 결과로 바꾸지 않는다."""
    monkeypatch.setattr(tool_runner, "get_tool", lambda name: FakeTool(DomainError("실패")))
    with pytest.raises(DomainError):
        await run_tool("housing_recommend_regions", HOUSING, TODAY)


@pytest.mark.anyio
async def test_policy_result_has_no_raw_income() -> None:
    """실제 정책 Tool을 돌린다. 저장할 입력·결과와 카드 어디에도 소득·자산 금액이 없다."""
    conditions = {
        "household": {"size": 1},
        "income": {"householdMonthlyKrw": 1_234_567, "healthInsuranceDependent": False},
        "originHousehold": {"monthlyIncomeKrw": 2_345_678, "totalAssetsKrw": 34_567_891},
        "asset": {"generalKrw": 45_678_912, "carValueKrw": 5_678_913, "ownsHome": False},
    }
    run = await run_tool("policy_judge_eligibility", conditions, TODAY)
    assert run.called
    assert run.saved_input["household"] == {"size": 1}
    saved = json.dumps([run.saved_input, run.result, build_policy_card(run.result)])
    for amount in ("1234567", "2345678", "34567891", "45678912", "5678913"):
        assert amount not in saved


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool_name, conditions, path, value",
    [
        (
            "housing_recommend_regions",
            {**HOUSING, "commute": {"maxMinutes": 987}},
            "conditions.commute.maxMinutes",
            "987",
        ),
        (
            "policy_judge_eligibility",
            {"income": {"householdMonthlyKrw": -987}},
            "conditions.income.householdMonthlyKrw",
            "987",
        ),
    ],
    ids=["지역", "정책"],
)
async def test_invalid_condition_error_has_path_but_no_value(
    tool_name: str, conditions: dict[str, Any], path: str, value: str
) -> None:
    """받을 수 없는 값이면 경로만 알린다. 로그에 찍히는 오류 전체에 사용자 값이 없다."""
    with pytest.raises(InvalidConditionError) as caught:
        await run_tool(tool_name, conditions, TODAY)
    assert caught.value.detail == {"paths": [path]}
    assert value not in "".join(traceback.format_exception(caught.value))
