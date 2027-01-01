"""Tool 결과 문구 테스트. 결과가 없거나 실패했는데 성공처럼 말하지 않는지 본다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_result_text.py -v
"""

from typing import Any

import pytest

from app.agent.result_text import (
    ANSWER_EXAMPLES,
    HOUSING_NAMES,
    ask_missing,
    describe_result,
    explain_error,
)
from app.agent.tool_inputs import build_housing_input, find_missing_housing
from app.agent.tool_runner import MISSING_REASON_CODES, InvalidConditionError
from app.core.exceptions import DomainError
from app.domains.housing.service import HousingDataUnavailableError
from app.domains.housing.workplace import (
    HousingAddressAmbiguousError,
    HousingAddressNotFoundError,
    HousingAddressOutOfRangeError,
)

HOUSING = "housing_recommend_regions"
POLICY = "policy_judge_eligibility"
SUGGESTION = {"path": "conditions.commute.maxMinutes", "value": 50, "region_count": 3}


def result(status: str, relax: list[Any] | None = None) -> dict[str, Any]:
    return {"status": status, "data": {"relax_suggestions": relax or []}, "assumptions": []}


@pytest.mark.parametrize(
    "tool_name, tool_result, expected",
    [
        (HOUSING, result("OK"), "찾았어요"),
        (HOUSING, result("NO_RESULT", [SUGGESTION]), "바꿔 볼 조건: 최대 통근 50분이면 3곳"),
        (HOUSING, result("NO_RESULT"), "예산이나 통근 조건을 바꿔"),
        (POLICY, result("OK"), "자격을 확인했어요"),
        (POLICY, result("NEED_MORE_INFO"), "조건이 더 필요해요"),
    ],
)
def test_text_follows_status(tool_name: str, tool_result: dict[str, Any], expected: str) -> None:
    text = describe_result(tool_name, tool_result)
    assert expected in text
    if tool_result["status"] != "OK":
        assert "찾았어요" not in text and "확인했어요" not in text


@pytest.mark.parametrize(
    "error, expected",
    [
        (HousingAddressNotFoundError(), "직장 위치를 찾지 못했어요"),
        (HousingAddressOutOfRangeError(), "서울에 있는 직장만"),
        (
            HousingAddressAmbiguousError(detail={"candidates": ["강남구 신사동", "은평구 신사동"]}),
            "후보: 강남구 신사동, 은평구 신사동",
        ),
        (InvalidConditionError(detail={"paths": ["conditions.person.birthDate"]}), "생년월일"),
    ],
)
def test_fixable_error_is_explained(error: Any, expected: str) -> None:
    assert expected in explain_error(error)


@pytest.mark.parametrize("error", [HousingDataUnavailableError(), DomainError()])
def test_other_error_is_not_explained(error: Any) -> None:
    """사용자가 고칠 수 없는 오류는 안내로 바꾸지 않는다. 턴이 실패로 끝난다."""
    assert explain_error(error) is None


def test_every_required_condition_has_name() -> None:
    assert set(HOUSING_NAMES) == set(ANSWER_EXAMPLES) == set(MISSING_REASON_CODES)
    tool_input, _ = build_housing_input({}, None)
    text = ask_missing([{"path": path} for path in find_missing_housing(tool_input)])
    assert "직장 위치" in text and "거래 유형" in text


def test_unknown_suggestion_is_not_promised() -> None:
    """문장으로 못 적는 제안만 있으면 제안이 있다고 말하지 않는다."""
    unknown = {**SUGGESTION, "path": "conditions.unknown"}
    text = describe_result(HOUSING, result("NO_RESULT", [unknown]))
    assert "바꿔 볼 조건" not in text and "예산이나 통근 조건을 바꿔" in text


@pytest.mark.parametrize("status", ["OK", "NO_RESULT"])
def test_assumed_rent_type_is_not_in_text(status: str) -> None:
    """월세 금액을 말한 사용자에게 거래 유형을 말하지 않았다고 하지 않는다."""
    assumed = [{"reason_code": "ADAPTER_DERIVED_MONTHLY_RENT"}]
    text = describe_result(HOUSING, {**result(status), "assumptions": assumed})
    assert text == describe_result(HOUSING, result(status))
