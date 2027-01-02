"""Tool 결과 문구 테스트. 결과가 없거나 실패했는데 성공처럼 말하지 않는지 본다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_result_text.py -v
"""

from typing import Any

import pytest

from app.agent.intent import TaskName
from app.agent.pending import make_pending
from app.agent.policy_questions import ASK_BIRTH_YEAR_TEXT
from app.agent.result_text import (
    ANSWER_EXAMPLES,
    HOUSING_NAMES,
    SAY_REQUEST_TEXT,
    ask_again,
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


def notice(code: str | None, *, previous: bool = False) -> dict[str, Any]:
    return {"sigungu_code": code, "is_previous": previous}


@pytest.mark.parametrize(
    ("notices", "asked", "expected"),
    [
        ([], ["11500"], "지금 강서구만 따로 모집하는 공고는 없어요"),
        ([], [], "지원정책을 확인해 드릴까요?"),
        ([notice(None)], [], "서울 전체에서 공고를 찾았어요"),
        ([notice("11500")], ["11500"], "공고를 찾았어요"),
        # 말한 구에는 없고 서울 전체 공고만 있다
        ([notice(None)], ["11500"], "지금 강서구만 따로 모집하는 공고는 없어요"),
        ([notice("11500", previous=True), notice(None)], ["11500"], "강서구만 따로"),
        # 말한 구 가운데 일부만 모집 중이다
        ([notice("11500", previous=True), notice("11440")], ["11500", "11440"], "강서구만 따로"),
        ([notice("11440")], ["11500", "11440"], "강서구만 따로"),
        # 이전 공고뿐이다
        ([notice("11500", previous=True)], ["11500"], "곧 시작하는 공고가 없어요"),
        ([notice(None, previous=True)], [], "곧 시작하는 공고가 없어요"),
    ],
)
def test_notice_text(notices: list[dict[str, Any]], asked: list[str], expected: str) -> None:
    """이전 공고뿐이거나 말한 구에 없으면 찾았다고 말하지 않는다."""
    tool_result = {"status": "OK" if notices else "NO_RESULT", "data": {"notices": notices}}
    text = describe_result("policy_search_notices", tool_result, {"district_codes": asked})
    assert expected in text
    if "찾았어요" not in expected:
        assert "찾았어요" not in text


@pytest.mark.parametrize("notices", [[], [notice(None)]], ids=["0건", "서울-전체만"])
def test_no_notice_text_does_not_point_to_card(notices: list[dict[str, Any]]) -> None:
    """말한 구에 공고가 없으면 카드도 없다. 대신 서울 전체 공고를 제안한다."""
    tool_result = {"status": "OK" if notices else "NO_RESULT", "data": {"notices": notices}}
    text = describe_result("policy_search_notices", tool_result, {"district_codes": ["11500"]})
    assert "카드" not in text
    assert text.endswith("서울 전체에서 신청할 수 있는 공고를 찾아드릴까요?")


# ---------------------------------------------------------------------------
# 물은 조건의 답을 읽지 못했을 때 다시 묻기. "응"에 같은 제안만 되풀이한 일이 있었다
# ---------------------------------------------------------------------------
ASKED_BIRTH = make_pending(
    TaskName.JUDGE_ELIGIBILITY,
    ["conditions.person.birthDate", "conditions.person.livesWithParents"],
)


@pytest.mark.parametrize("text", ["30세", "만 29세야", "나는 만 30살이에요.", "서른 살"])
def test_age_asks_birth_year(text: str) -> None:
    """나이로는 태어난 해를 정할 수 없어 저장하지 않고 출생연도를 묻는다."""
    assert ask_again(ASKED_BIRTH, text, {}) == ASK_BIRTH_YEAR_TEXT


@pytest.mark.parametrize("text", ["30세까지 가능해?", "확정일자가 뭐야?", "30분", "글쎄"])
def test_other_words_are_left_to_llm(text: str) -> None:
    assert ask_again(ASKED_BIRTH, text, {}) is None


def test_age_is_ignored_when_birth_was_not_asked() -> None:
    assert ask_again(None, "30세", {}) is None


def test_yes_repeats_asked_conditions() -> None:
    answer = ask_again(ASKED_BIRTH, "응", {})
    assert answer is not None
    assert "출생연도, 부모님과 함께 사는지" in answer and "1999년생이야" in answer


def test_yes_repeats_region_conditions() -> None:
    pending = make_pending(TaskName.RECOMMEND_REGIONS, ["conditions.housing.rentTypes"])
    answer = ask_again(pending, "응", {})
    assert answer is not None and "거래 유형" in answer and "월세 상한" not in answer


def test_yes_without_question_asks_for_request() -> None:
    assert ask_again(None, "응", {}) == SAY_REQUEST_TEXT
