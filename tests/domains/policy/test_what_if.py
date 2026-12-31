"""What-if 재판정 테스트. (ai #55, REQ-037, D-06)

가정 조건으로 다시 판정하고, 원래 조건(요청)은 바뀌지 않는지(원본 보존) 확인한다.
입력은 모두 합성 값이다.
"""

import pytest

from app.domains.policy.schemas import (
    ConditionId,
    PolicyConditions,
    PolicyId,
    PolicyJudgeRequest,
    WhatIfChange,
    WhatIfChangeKind,
)
from app.domains.policy.service import WHAT_IF_WARNING, policy_judge_eligibility
from app.domains.policy.what_if import (
    OVERRIDABLE_PATHS,
    EmptyOverridesError,
    InvalidOverridePathError,
    InvalidOverrideValueError,
    apply_overrides,
)
from tests.domains.policy.test_engine import BASE, EVAL_DATE

pytestmark = pytest.mark.anyio

SEOUL = PolicyId.SEOUL_YOUTH_MONTHLY_RENT
MOLIT = PolicyId.MOLIT_YOUTH_MONTHLY_RENT
RENT = "conditions.lease.monthlyRentKrw"
SIGUNGU = "conditions.lease.sigunguCode"


def request(**extra) -> PolicyJudgeRequest:
    ctx = {"evaluation_date": EVAL_DATE.isoformat()}
    return PolicyJudgeRequest.model_validate({**BASE, "execution_context": ctx, **extra})


def by_id(result) -> dict:
    return {p.policy_id: p for p in result.data.policies}


# ---------------------------------------------------------------------------
# 가정 조건 재판정
# ---------------------------------------------------------------------------
async def test_moving_out_of_seoul_changes_only_seoul_policy() -> None:
    result = await policy_judge_eligibility(request(overrides={SIGUNGU: "41135"}))
    policies = by_id(result)

    seoul = policies[SEOUL].what_if_changes
    assert (
        WhatIfChange(
            kind=WhatIfChangeKind.ELIGIBILITY_STATUS, before="ELIGIBLE", after="INELIGIBLE"
        )
        in seoul
    )
    assert (
        WhatIfChange(
            kind=WhatIfChangeKind.CONDITION_RESULT,
            condition_id=ConditionId.RESIDENCE_REGION,
            before="PASS",
            after="FAIL",
        )
        in seoul
    )
    assert WhatIfChange(kind=WhatIfChangeKind.MONTHLY_BENEFIT, before=200_000, after=None) in seoul
    assert policies[MOLIT].what_if_changes == []
    assert [c.policy_id for c in result.data.cost_comparisons] == [MOLIT]


async def test_lower_rent_changes_benefit_and_housing_cost() -> None:
    result = await policy_judge_eligibility(request(overrides={RENT: 150_000}))
    seoul = by_id(result)[SEOUL]

    assert seoul.eligibility_status == "ELIGIBLE"
    assert seoul.what_if_changes == [
        WhatIfChange(kind=WhatIfChangeKind.MONTHLY_BENEFIT, before=200_000, after=150_000)
    ]
    cost = {c.policy_id: c for c in result.data.cost_comparisons}[SEOUL]
    assert (cost.before_monthly_krw, cost.after_monthly_krw) == (150_000 + 70_000, 70_000)


async def test_same_value_gives_empty_changes() -> None:
    result = await policy_judge_eligibility(request(overrides={RENT: 500_000}))
    assert all(p.what_if_changes == [] for p in result.data.policies)


async def test_unknown_value_asks_for_more_info() -> None:
    result = await policy_judge_eligibility(request(overrides={SIGUNGU: None}))

    assert result.status == "NEED_MORE_INFO"
    assert SIGUNGU in {m.path for m in result.missing_fields}
    assert by_id(result)[SEOUL].eligibility_status == "NEED_MORE_INFO"


async def test_what_if_result_has_warning_and_real_result_does_not() -> None:
    what_if = await policy_judge_eligibility(request(overrides={RENT: 150_000}))
    real = await policy_judge_eligibility(request())

    assert what_if.warnings == [WHAT_IF_WARNING]
    assert real.warnings == []
    assert all(p.what_if_changes is None for p in real.data.policies)


async def test_changes_do_not_include_input_values() -> None:
    income = "conditions.income.householdMonthlyKrw"
    result = await policy_judge_eligibility(request(overrides={income: 9_876_543}))

    assert "9876543" not in result.model_dump_json()


# ---------------------------------------------------------------------------
# 원본 보존: 원래 조건·요청은 바뀌지 않는다
# ---------------------------------------------------------------------------
async def test_request_is_not_changed() -> None:
    req = request(overrides={RENT: 150_000, SIGUNGU: "41135"})
    before = req.model_dump()

    await policy_judge_eligibility(req)

    assert req.model_dump() == before
    assert req.lease.monthly_rent_krw == 500_000


async def test_real_result_after_what_if_is_unchanged() -> None:
    first = await policy_judge_eligibility(request())
    await policy_judge_eligibility(request(overrides={RENT: 150_000}))
    second = await policy_judge_eligibility(request())

    assert first == second


def test_apply_overrides_returns_new_conditions() -> None:
    original = PolicyConditions.model_validate(BASE)
    changed = apply_overrides(original, {RENT: 150_000})

    assert changed.lease.monthly_rent_krw == 150_000
    assert original.lease.monthly_rent_krw == 500_000
    assert changed.lease.maintenance_fee_krw == original.lease.maintenance_fee_krw


# ---------------------------------------------------------------------------
# 잘못된 가정값
# ---------------------------------------------------------------------------
async def test_empty_overrides_is_bad_request() -> None:
    with pytest.raises(EmptyOverridesError):
        await policy_judge_eligibility(request(overrides={}))


async def test_unknown_path_is_bad_request() -> None:
    with pytest.raises(InvalidOverridePathError) as e:
        await policy_judge_eligibility(request(overrides={"conditions.lease.color": "red"}))
    assert e.value.code == "POLICY_INVALID_OVERRIDE_PATH"
    assert e.value.detail == {"paths": ["conditions.lease.color"]}


async def test_invalid_value_reports_path_without_value() -> None:
    with pytest.raises(InvalidOverrideValueError) as e:
        await policy_judge_eligibility(request(overrides={RENT: -12_345}))
    assert e.value.code == "POLICY_INVALID_OVERRIDE_VALUE"
    assert e.value.detail == {"paths": [RENT]}
    assert "12345" not in str(e.value) and "-12" not in str(e.value.detail)


def test_overridable_paths_match_condition_fields() -> None:
    assert len(OVERRIDABLE_PATHS) >= 30
    for path, (group, field) in OVERRIDABLE_PATHS.items():
        assert path.startswith("conditions.")
        assert group in PolicyConditions.model_fields, path
        group_model = PolicyConditions.model_fields[group].annotation
        assert field in group_model.model_fields, path
