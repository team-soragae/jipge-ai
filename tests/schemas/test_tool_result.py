"""ToolResult 공통 모델 테스트.

기준: docs/tools/common-contract.md 4.1·6·6.1절.
"""

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.tool_result import (
    Assumption,
    SourceRef,
    ToolResult,
    ToolResultStatus,
)

MOCKS_DIR = Path(__file__).resolve().parents[2] / "app" / "tools" / "mocks"


def make_result(**overrides: Any) -> dict[str, Any]:
    """계약 6절 형식의 정상 ToolResult dict. 테스트마다 한 곳만 바꿔 쓴다."""
    result: dict[str, Any] = {
        "status": "OK",
        "data": {"items": []},
        "missing_fields": [],
        "warnings": [
            {
                "code": "STALE_DATA",
                "severity": "WARNING",
                "message_key": "warning.stale_data",
                "safe_message": "저장된 데이터 기준 결과입니다.",
            }
        ],
        "assumptions": [],
        "basis": {
            "evaluation_date": "2026-12-24",
            "sources": [{"title": "테스트 출처", "page": 1}],
            "calculation_codes": [],
        },
        "rule_version": "test-rules-1",
        "data_version": None,
    }
    result.update(overrides)
    return result


# ----------------------------------------------------------------------------
# 1. 목업 JSON 통과 (계약 테스트)
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename",
    ["housing_recommend_regions.json", "policy_judge_eligibility.json"],
)
def test_mock_matches_tool_result_contract(filename: str) -> None:
    raw = json.loads((MOCKS_DIR / filename).read_text(encoding="utf-8"))

    result = ToolResult[dict].model_validate(raw)

    assert result.status in ToolResultStatus


def test_valid_result_passes() -> None:
    result = ToolResult[dict].model_validate(make_result())

    assert result.status is ToolResultStatus.OK
    assert result.basis.evaluation_date == date(2026, 12, 24)


# ----------------------------------------------------------------------------
# 2. 실패해야 하는 경우
# ----------------------------------------------------------------------------


def _add_unknown_field(r: dict[str, Any]) -> None:
    r["extra_field"] = 1


def _lowercase_status(r: dict[str, Any]) -> None:
    r["status"] = "ok"


def _drop_safe_message(r: dict[str, Any]) -> None:
    del r["warnings"][0]["safe_message"]


def _page_zero(r: dict[str, Any]) -> None:
    r["basis"]["sources"][0]["page"] = 0


def _drop_evaluation_date(r: dict[str, Any]) -> None:
    del r["basis"]["evaluation_date"]


def _drop_warnings(r: dict[str, Any]) -> None:
    del r["warnings"]


def _drop_rule_version(r: dict[str, Any]) -> None:
    del r["rule_version"]


def _drop_data_version(r: dict[str, Any]) -> None:
    del r["data_version"]


def _unknown_field_in_nested(r: dict[str, Any]) -> None:
    r["basis"]["sources"][0]["extra_field"] = "x"


@pytest.mark.parametrize(
    ("mutate", "loc"),
    [
        (_add_unknown_field, ("extra_field",)),
        (_lowercase_status, ("status",)),
        (_drop_safe_message, ("warnings", 0, "safe_message")),
        (_page_zero, ("basis", "sources", 0, "page")),
        (_drop_evaluation_date, ("basis", "evaluation_date")),
        (_drop_warnings, ("warnings",)),
        (_drop_rule_version, ("rule_version",)),
        (_drop_data_version, ("data_version",)),
        (_unknown_field_in_nested, ("basis", "sources", 0, "extra_field")),
    ],
    ids=lambda v: v.__name__.lstrip("_") if callable(v) else None,
)
def test_contract_violation_fails(
    mutate: Callable[[dict[str, Any]], None], loc: tuple[str | int, ...]
) -> None:
    raw = make_result()
    mutate(raw)

    with pytest.raises(ValidationError) as exc_info:
        ToolResult[dict].model_validate(raw)

    # 다른 이유로 떨어진 게 아니라, 바꾼 그 위치에서 떨어졌는지 확인한다.
    assert [e["loc"] for e in exc_info.value.errors()] == [loc]


def test_assumption_value_rejects_non_json() -> None:
    """6.1절: value는 JSON 값만. date 객체는 JSON 타입이 아니다."""
    with pytest.raises(ValidationError):
        Assumption(path="conditions.x", value=date(2026, 12, 24), reason_code="R")


def test_source_ref_requires_only_title() -> None:
    source = SourceRef(title="출처")

    assert source.url is None
    assert source.page is None


# ----------------------------------------------------------------------------
# 3. 통과해야 하는 경계
# ----------------------------------------------------------------------------


def test_need_more_info_without_data_passes() -> None:
    """4.1절: Adapter가 Tool을 부르지 않고 NEED_MORE_INFO를 만들면 data는 null."""
    raw = make_result(
        status="NEED_MORE_INFO",
        data=None,
        missing_fields=[{"path": "conditions.budget.monthlyRentMaxKrw", "reason_code": "MISSING"}],
    )

    result = ToolResult[dict].model_validate(raw)

    assert result.data is None
    assert result.missing_fields[0].required_by == []


def test_versions_can_be_null() -> None:
    result = ToolResult[dict].model_validate(make_result(rule_version=None, data_version=None))

    assert result.rule_version is None
    assert result.data_version is None


@pytest.mark.parametrize("value", [None, True, 1, 1.5, "s", [1, "a"], {"k": [None]}])
def test_assumption_value_accepts_json(value: Any) -> None:
    assumption = Assumption(path="conditions.x", value=value, reason_code="R")

    assert assumption.value == value
