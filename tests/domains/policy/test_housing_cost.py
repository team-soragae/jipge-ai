"""지원 전후 주거비 비교 범위 테스트. (ai #56, REQ-038, D-30·33)

계산식은 test_engine.py(case 25~27)가 본다. 여기서는 이슈 완료 조건 두 가지를 확인한다.
- 월세 지원 정책 2개(국토부·서울시)만 비교한다. 공공임대는 비교하지 않는다.
- 대출 이자는 넣지 않는다: 지원 전 = 월세 + 관리비, 지원 후 = max(0, 월세 - 월 지원액) + 관리비.
입력은 모두 합성 값이다.
"""

from app.domains.policy.engine import COST_COMPARE_CODE, judge_eligibility
from app.domains.policy.schemas import PolicyConditions, PolicyId
from tests.domains.policy.test_engine import BASE, EVAL_DATE

RENT_POLICIES = {PolicyId.MOLIT_YOUTH_MONTHLY_RENT, PolicyId.SEOUL_YOUTH_MONTHLY_RENT}


def test_only_two_monthly_rent_policies_are_compared() -> None:
    outcome = judge_eligibility(
        PolicyConditions.model_validate(BASE), evaluation_date=EVAL_DATE, policy_ids=list(PolicyId)
    )
    assert {c.policy_id for c in outcome.data.cost_comparisons} == RENT_POLICIES
    public = [p for p in outcome.data.policies if p.policy_id not in RENT_POLICIES]
    assert public and all(p.eligibility_status == "NOT_SUPPORTED" for p in public)


def test_loan_interest_is_not_included() -> None:
    data = {**BASE, "asset": {**BASE["asset"], "deposit_loan_krw": 8_000_000}}
    outcome = judge_eligibility(PolicyConditions.model_validate(data), evaluation_date=EVAL_DATE)

    rent, fee = BASE["lease"]["monthly_rent_krw"], BASE["lease"]["maintenance_fee_krw"]
    assert outcome.data.cost_comparisons
    for c in outcome.data.cost_comparisons:
        assert c.before_monthly_krw == rent + fee
        assert c.after_monthly_krw == max(0, rent - c.monthly_support_krw) + fee
        assert c.calculation_code == COST_COMPARE_CODE
        assert c.is_estimate is True
