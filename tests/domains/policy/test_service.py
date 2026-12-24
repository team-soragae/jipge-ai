"""정책 판정 service·Tool 등록 테스트. (ai #51, REQ-033~036·038)

엔진 계산은 test_engine.py가 검증한다. 여기서는 ToolResult 모양, 규칙 버전 선택,
지원하지 않는 입력, Tool Registry 등록만 본다. 입력은 모두 합성 값이다.
"""

from datetime import date

import pytest
from pydantic import ValidationError

from app.core.exceptions import BadRequestError
from app.domains.policy.engine import judge_eligibility
from app.domains.policy.rules import latest_rule_version
from app.domains.policy.schemas import PolicyConditions, PolicyId, PolicyJudgeRequest
from app.domains.policy.service import policy_judge_eligibility
from app.tools.base import Domain
from app.tools.registry import get_tool, list_tools
from tests.domains.policy.test_engine import BASE, EVAL_DATE

pytestmark = pytest.mark.anyio

TOOL_NAME = "policy_judge_eligibility"


def request(**extra) -> PolicyJudgeRequest:
    ctx = {"evaluation_date": EVAL_DATE.isoformat()}
    return PolicyJudgeRequest.model_validate({**BASE, "execution_context": ctx, **extra})


async def test_wraps_engine_outcome_as_tool_result() -> None:
    result = await policy_judge_eligibility(request())
    outcome = judge_eligibility(PolicyConditions.model_validate(BASE), evaluation_date=EVAL_DATE)

    assert result.status == outcome.status == "OK"
    assert result.data == outcome.data
    assert result.missing_fields == outcome.missing_fields
    assert result.assumptions == outcome.assumptions
    assert result.basis.evaluation_date == EVAL_DATE
    assert result.basis.sources == outcome.sources
    assert result.basis.calculation_codes == outcome.calculation_codes
    assert result.rule_version == outcome.rule_version
    assert result.warnings == []
    assert result.data_version is None


async def test_result_has_common_contract_fields() -> None:
    dumped = (await policy_judge_eligibility(request())).model_dump(mode="json")

    assert list(dumped) == [
        "status",
        "data",
        "missing_fields",
        "warnings",
        "assumptions",
        "basis",
        "rule_version",
        "data_version",
    ]
    assert list(dumped["basis"]) == ["evaluation_date", "sources", "calculation_codes"]


async def test_need_more_info_on_empty_conditions() -> None:
    req = PolicyJudgeRequest.model_validate(
        {"execution_context": {"evaluation_date": EVAL_DATE.isoformat()}}
    )

    result = await policy_judge_eligibility(req)

    assert result.status == "NEED_MORE_INFO"
    assert result.missing_fields


async def test_policy_ids_are_passed_to_engine() -> None:
    result = await policy_judge_eligibility(request(policy_ids=["SEOUL_YOUTH_MONTHLY_RENT"]))

    assert [p.policy_id for p in result.data.policies] == [PolicyId.SEOUL_YOUTH_MONTHLY_RENT]


async def test_rule_version_none_uses_latest() -> None:
    result = await policy_judge_eligibility(request())

    assert result.rule_version == latest_rule_version()


async def test_explicit_rule_version_is_used() -> None:
    version = latest_rule_version()
    ctx = {"evaluation_date": EVAL_DATE.isoformat(), "rule_version": version}

    result = await policy_judge_eligibility(request(execution_context=ctx))

    assert result.rule_version == version


async def test_unknown_rule_version_is_bad_request() -> None:
    ctx = {"evaluation_date": EVAL_DATE.isoformat(), "rule_version": "policy-rules-1999.1"}

    with pytest.raises(BadRequestError):
        await policy_judge_eligibility(request(execution_context=ctx))


async def test_what_if_overrides_not_supported_yet() -> None:
    with pytest.raises(BadRequestError):
        await policy_judge_eligibility(request(overrides={"conditions.lease.monthlyRentKrw": 1}))


def test_execution_context_is_required() -> None:
    with pytest.raises(ValidationError):
        PolicyJudgeRequest.model_validate(BASE)


def test_unknown_input_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        request(user_id="u1")


async def test_evaluation_date_comes_from_context() -> None:
    """기준일은 LLM 인자가 아니라 execution_context에서 온다."""
    born = {**BASE, "person": {**BASE["person"], "birth_date": "1996-12-20"}}
    before = PolicyJudgeRequest.model_validate(
        {**born, "execution_context": {"evaluation_date": "2026-12-19"}}
    )
    after = PolicyJudgeRequest.model_validate(
        {**born, "execution_context": {"evaluation_date": "2026-12-20"}}
    )

    r1 = await policy_judge_eligibility(before)
    r2 = await policy_judge_eligibility(after)

    assert r1.basis.evaluation_date == date(2026, 12, 19)
    assert r2.basis.evaluation_date == date(2026, 12, 20)


def test_tool_is_registered_under_policy_domain() -> None:
    tool = get_tool(TOOL_NAME)

    assert tool.metadata == {"domain": Domain.POLICY.value}
    assert tool in list_tools(Domain.POLICY)
    assert tool.args_schema is PolicyJudgeRequest


async def test_tool_invoke_returns_same_result_as_service() -> None:
    args = {**BASE, "execution_context": {"evaluation_date": EVAL_DATE.isoformat()}}

    via_tool = await get_tool(TOOL_NAME).ainvoke(args)
    direct = await policy_judge_eligibility(request())

    assert via_tool == direct
