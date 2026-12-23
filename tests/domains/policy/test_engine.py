"""정책 판정 엔진 테스트. (ai #51, REQ-033~036·038)

기준: jipge-docs 정책 판정 설계서 v1.0 7절 경계값 27개(test_case_XX), 명세 v0.2 12절 예시.
설계서 7절처럼 "나머지 조건은 모두 PASS인 입력"(BASE)에서 해당 값만 바꾼다.
입력은 모두 합성 값이다.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.domains.policy.engine import (
    RC_BENEFIT_RENT_UNKNOWN,
    RC_HOUSING_BENEFIT_DEDUCTION_UNKNOWN,
    RC_MAINTENANCE_FEE_UNKNOWN,
    aggregate_status,
    converted_rent,
    judge_eligibility,
    won,
)
from app.domains.policy.engine import Path as P
from app.domains.policy.schemas import (
    ConditionId,
    ConditionOutcome,
    EligibilityStatus,
    PolicyConditions,
    PolicyEligibility,
    PolicyId,
    PolicyJudgeOutcome,
)

MOLIT = PolicyId.MOLIT_YOUTH_MONTHLY_RENT
SEOUL = PolicyId.SEOUL_YOUTH_MONTHLY_RENT
EVAL_DATE = date(2026, 12, 18)
MOCK_PATH = Path(__file__).parents[3] / "app" / "tools" / "mocks" / "policy_judge_eligibility.json"

# 두 정책의 조건이 모두 PASS인 입력
BASE: dict = {
    "person": {
        "birth_date": "1998-05-01",
        "lives_with_parents": False,
        "marital_status": "NEVER_MARRIED",
        "has_children": False,
    },
    "household": {"size": 1},
    "income": {
        "household_monthly_krw": 2_000_000,
        "health_insurance_dependent": False,
        "insured_household_size": 1,
        "insured_household_monthly_krw": 2_000_000,
    },
    "origin_household": {
        "size": 3,
        "monthly_income_krw": 5_000_000,
        "total_assets_krw": 300_000_000,
    },
    "asset": {
        "general_krw": 15_000_000,
        "car_value_krw": 0,
        "owns_home": False,
        "owns_residential_officetel": False,
    },
    "lease": {
        "sigungu_code": "11620",
        "tenure_type": "MONTHLY_RENT",
        "is_public_rental": False,
        "deposit_krw": 10_000_000,
        "monthly_rent_krw": 500_000,
        "maintenance_fee_krw": 70_000,
        "co_tenant_count": 1,
        "landlord_relation": "NONE",
        "contract_holder": "SELF",
    },
    "benefit": {
        "basic_livelihood_recipient": False,
        "current_programs": [],
        "past_programs": [],
    },
}


def make(**changes) -> PolicyConditions:
    """BASE에서 group__field 값만 바꾼 입력. 값을 None으로 주면 '모름'."""
    data = {group: dict(fields) for group, fields in BASE.items()}
    for key, value in changes.items():
        group, field = key.split("__")
        data[group][field] = value
    return PolicyConditions.model_validate(data)


def judge(conditions: PolicyConditions, **kw) -> PolicyJudgeOutcome:
    return judge_eligibility(conditions, evaluation_date=kw.pop("evaluation_date", EVAL_DATE), **kw)


def policy(outcome: PolicyJudgeOutcome, policy_id: PolicyId) -> PolicyEligibility:
    return next(p for p in outcome.data.policies if p.policy_id is policy_id)


def cond(outcome: PolicyJudgeOutcome, policy_id: PolicyId, condition_id: ConditionId):
    return next(c for c in policy(outcome, policy_id).conditions if c.condition_id is condition_id)


def notice_codes(outcome: PolicyJudgeOutcome, policy_id: PolicyId) -> list[str]:
    return [n.code for n in policy(outcome, policy_id).notices]


def missing(outcome: PolicyJudgeOutcome) -> dict[str, tuple[str, list[str]]]:
    return {m.path: (m.reason_code, m.required_by) for m in outcome.missing_fields}


PASS, FAIL, UNKNOWN = ConditionOutcome.PASS, ConditionOutcome.FAIL, ConditionOutcome.UNKNOWN


# ---------------------------------------------------------------------------
# 기준 입력
# ---------------------------------------------------------------------------


def test_base_input_is_eligible_for_both() -> None:
    outcome = judge(make())
    assert outcome.status == "OK"
    for pid, count in ((MOLIT, 11), (SEOUL, 15)):
        p = policy(outcome, pid)
        assert p.eligibility_status is EligibilityStatus.ELIGIBLE
        assert len(p.conditions) == count
        assert all(c.result is PASS for c in p.conditions)
    assert outcome.missing_fields == []


# ---------------------------------------------------------------------------
# 설계서 7절 경계값 1~27
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "expected"), [(1991, PASS), (1990, FAIL), (2007, PASS), (2008, FAIL)]
)
def test_case_01_molit_birth_year(year: int, expected: ConditionOutcome) -> None:
    outcome = judge(make(person__birth_date=f"{year}-06-01"))
    assert cond(outcome, MOLIT, ConditionId.AGE).result is expected


def test_case_02_molit_income_at_limit() -> None:
    # 2,197,919 × 0.7 = 1,538,543.3 → 1,538,543 (1인 60%와 같음)
    outcome = judge(make(income__household_monthly_krw=2_197_919))
    c = cond(outcome, MOLIT, ConditionId.INCOME)
    assert (c.result, c.reason_code, c.safe_actual) == (
        PASS,
        "POLICY_INCOME_WITHIN_RANGE",
        "기준 이하",
    )


def test_case_03_molit_income_over_limit() -> None:
    outcome = judge(make(income__household_monthly_krw=2_197_920))
    c = cond(outcome, MOLIT, ConditionId.INCOME)
    assert (c.result, c.reason_code, c.safe_actual) == (
        FAIL,
        "POLICY_INCOME_ABOVE_MAX",
        "기준 초과",
    )
    assert "MOLIT_INCOME_ESTIMATE" in notice_codes(outcome, MOLIT)


def test_case_04_molit_asset_without_loan() -> None:
    at_limit = judge(make(asset__general_krw=122_000_000))
    assert cond(at_limit, MOLIT, ConditionId.ASSET).result is PASS
    assert P.ASSET_DEPOSIT_LOAN not in missing(at_limit)  # 넘지 않으면 대출을 묻지 않는다

    over = judge(make(asset__general_krw=122_000_001))
    c = cond(over, MOLIT, ConditionId.ASSET)
    assert (c.result, c.reason_code) == (UNKNOWN, "POLICY_ASSET_UNKNOWN")
    assert missing(over)[P.ASSET_DEPOSIT_LOAN] == ("POLICY_ASSET_UNKNOWN", [MOLIT.value])


def test_case_05_molit_asset_with_loan() -> None:
    outcome = judge(make(asset__general_krw=122_000_001, asset__deposit_loan_krw=1))
    assert cond(outcome, MOLIT, ConditionId.ASSET).result is PASS


# 6~10번 공통: 1998-12-19생, 기준일에 만 27세, 미혼, 무자녀
AGE_27 = {"person__birth_date": "1998-12-19"}
NO_ORIGIN = {
    "origin_household__size": None,
    "origin_household__monthly_income_krw": None,
    "origin_household__total_assets_krw": None,
}
ORIGIN_PATHS = [P.ORIGIN_SIZE, P.ORIGIN_INCOME, P.ORIGIN_ASSETS]


def test_case_06_origin_needs_local_approval() -> None:
    # 평가액 1,400,000 ≥ 1인 중위 50% 1,282,119
    outcome = judge(make(**AGE_27, **NO_ORIGIN, income__household_monthly_krw=2_000_000))
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (UNKNOWN, "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL")
    assert [m.path for m in outcome.missing_fields] == ORIGIN_PATHS
    assert "ORIGIN_EXEMPTION_LOCAL_APPROVAL" in notice_codes(outcome, MOLIT)


def test_case_07_origin_unknown_below_half_median() -> None:
    # 평가액 1,260,000 < 1,282,119
    outcome = judge(make(**AGE_27, **NO_ORIGIN, income__household_monthly_krw=1_800_000))
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (UNKNOWN, "POLICY_ORIGIN_UNKNOWN")
    assert "ORIGIN_EXEMPTION_LOCAL_APPROVAL" not in notice_codes(outcome, MOLIT)


def test_case_08_origin_exempt_at_age_30() -> None:
    outcome = judge(make(**NO_ORIGIN, person__birth_date="1996-12-18"))
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (PASS, "POLICY_ORIGIN_EXEMPT")
    assert not any(m.path in ORIGIN_PATHS for m in outcome.missing_fields)  # 면제면 묻지 않는다


def test_case_09_origin_within_limit() -> None:
    # 원가구 3인, 7,655,765 × 0.7 = 5,359,035.5 → 5,359,035 ≤ 5,359,036
    outcome = judge(
        make(
            **AGE_27,
            origin_household__size=3,
            origin_household__monthly_income_krw=7_655_765,
            origin_household__total_assets_krw=470_000_000,
        )
    )
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (PASS, "POLICY_ORIGIN_WITHIN_LIMIT")


def test_case_10_origin_assets_over_limit() -> None:
    outcome = judge(
        make(
            **AGE_27,
            origin_household__size=3,
            origin_household__monthly_income_krw=7_655_765,
            origin_household__total_assets_krw=470_000_001,
        )
    )
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_ORIGIN_LIMIT_EXCEEDED")


def test_case_11_molit_duplicate_current_seoul() -> None:
    outcome = judge(make(benefit__current_programs=["SEOUL_YOUTH_MONTHLY_RENT"]))
    c = cond(outcome, MOLIT, ConditionId.DUPLICATE_BENEFIT)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_DUPLICATE_BENEFIT")


@pytest.mark.parametrize(
    ("year", "months", "expected", "reason"),
    [
        (1986, None, PASS, "POLICY_AGE_WITHIN_RANGE"),
        (1985, None, UNKNOWN, "POLICY_MILITARY_SERVICE_UNKNOWN"),
        (1985, 6, PASS, "POLICY_AGE_EXTENDED_BY_MILITARY"),
        (1984, 12, PASS, "POLICY_AGE_EXTENDED_BY_MILITARY"),
        (1983, 24, PASS, "POLICY_AGE_EXTENDED_BY_MILITARY"),
        (1982, 24, FAIL, "POLICY_AGE_OUT_OF_RANGE"),
    ],
)
def test_case_12_seoul_birth_year_military(
    year: int, months: int | None, expected: ConditionOutcome, reason: str
) -> None:
    outcome = judge(
        make(person__birth_date=f"{year}-06-01", person__military_service_months=months)
    )
    c = cond(outcome, SEOUL, ConditionId.AGE)
    assert (c.result, c.reason_code) == (expected, reason)


@pytest.mark.parametrize(
    ("amount", "expected", "reason"),
    [
        (1_230_834, FAIL, "POLICY_INCOME_BELOW_MIN"),
        (1_230_835, PASS, "POLICY_INCOME_WITHIN_RANGE"),
        (3_846_357, PASS, "POLICY_INCOME_WITHIN_RANGE"),
        (3_846_358, FAIL, "POLICY_INCOME_ABOVE_MAX"),
    ],
)
def test_case_13_seoul_income_range(amount: int, expected: ConditionOutcome, reason: str) -> None:
    outcome = judge(make(income__insured_household_monthly_krw=amount))
    c = cond(outcome, SEOUL, ConditionId.INCOME)
    assert (c.result, c.reason_code) == (expected, reason)


def test_case_14_seoul_rent_at_limits() -> None:
    outcome = judge(make(lease__deposit_krw=80_000_000, lease__monthly_rent_krw=600_000))
    c = cond(outcome, SEOUL, ConditionId.RENT_LIMIT)
    assert (c.result, c.reason_code) == (PASS, "POLICY_RENT_WITHIN_LIMIT")


def test_case_15_seoul_deposit_over_limit() -> None:
    outcome = judge(make(lease__deposit_krw=80_000_001, lease__monthly_rent_krw=300_000))
    c = cond(outcome, SEOUL, ConditionId.RENT_LIMIT)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_RENT_LIMIT_EXCEEDED")


def test_case_16_seoul_converted_rent_within() -> None:
    assert converted_rent(50_000_000, 620_000, rate=Decimal("0.045"), unit=1000) == 807_000
    outcome = judge(make(lease__deposit_krw=50_000_000, lease__monthly_rent_krw=620_000))
    c = cond(outcome, SEOUL, ConditionId.RENT_LIMIT)
    assert (c.result, c.reason_code) == (PASS, "POLICY_RENT_WITHIN_CONVERTED_LIMIT")


def test_case_17_seoul_converted_rent_over() -> None:
    assert converted_rent(40_000_000, 800_000, rate=Decimal("0.045"), unit=1000) == 950_000
    outcome = judge(make(lease__deposit_krw=40_000_000, lease__monthly_rent_krw=800_000))
    c = cond(outcome, SEOUL, ConditionId.RENT_LIMIT)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_RENT_LIMIT_EXCEEDED")


def test_case_18_seoul_co_tenant_share() -> None:
    outcome = judge(
        make(
            lease__co_tenant_count=2,
            lease__deposit_krw=120_000_000,
            lease__monthly_rent_krw=800_000,
        )
    )
    c = cond(outcome, SEOUL, ConditionId.RENT_LIMIT)
    assert (c.result, c.reason_code) == (PASS, "POLICY_RENT_WITHIN_LIMIT")
    assert c.safe_actual == "보증금 6,000만 원 / 월세 40만 원"  # 분담액
    assert "SELF_CHECK_CO_TENANT_ONE_APPLICANT" in notice_codes(outcome, SEOUL)


@pytest.mark.parametrize(("general", "expected"), [(130_000_000, PASS), (130_000_001, FAIL)])
def test_case_19_seoul_asset(general: int, expected: ConditionOutcome) -> None:
    outcome = judge(make(asset__general_krw=general))
    assert cond(outcome, SEOUL, ConditionId.ASSET).result is expected


@pytest.mark.parametrize(("car", "expected"), [(24_999_999, PASS), (25_000_000, FAIL)])
def test_case_20_seoul_car_value(car: int, expected: ConditionOutcome) -> None:
    outcome = judge(make(asset__car_value_krw=car))
    assert cond(outcome, SEOUL, ConditionId.CAR_VALUE).result is expected


def test_case_21_residential_officetel() -> None:
    outcome = judge(make(asset__owns_residential_officetel=True))
    assert cond(outcome, SEOUL, ConditionId.HOME_OWNERSHIP).result is FAIL
    assert cond(outcome, MOLIT, ConditionId.HOME_OWNERSHIP).result is PASS


def test_case_22_landlord_sibling() -> None:
    outcome = judge(make(lease__landlord_relation="OTHER_WITHIN_2ND_DEGREE"))
    assert cond(outcome, SEOUL, ConditionId.LANDLORD_RELATION).result is PASS
    assert cond(outcome, MOLIT, ConditionId.LANDLORD_RELATION).result is FAIL


def test_case_23_seoul_married_with_children() -> None:
    outcome = judge(
        make(
            person__marital_status="MARRIED",
            person__has_children=True,
            person__spouse_birth_date="1997-01-01",
        )
    )
    c = cond(outcome, SEOUL, ConditionId.HOUSEHOLD_TYPE)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_HOUSEHOLD_TYPE_NOT_MATCHED")


def test_case_24_seoul_past_benefit() -> None:
    outcome = judge(make(benefit__past_programs=["SEOUL_YOUTH_MONTHLY_RENT"]))
    c = cond(outcome, SEOUL, ConditionId.DUPLICATE_BENEFIT)
    assert (c.result, c.reason_code) == (FAIL, "POLICY_PAST_BENEFIT_LIMIT")


def test_case_25_benefit_and_cost_comparison() -> None:
    outcome = judge(make(lease__monthly_rent_krw=150_000, lease__maintenance_fee_krw=50_000))
    for pid in (MOLIT, SEOUL):
        assert policy(outcome, pid).benefit.monthly_amount_krw == 150_000
    seoul = next(c for c in outcome.data.cost_comparisons if c.policy_id is SEOUL)
    assert (seoul.monthly_support_krw, seoul.before_monthly_krw, seoul.after_monthly_krw) == (
        150_000,
        200_000,
        50_000,
    )


def test_case_26_seoul_housing_voucher_deduction() -> None:
    outcome = judge(
        make(lease__monthly_rent_krw=200_000, benefit__seoul_housing_voucher_krw=120_000)
    )
    benefit = policy(outcome, SEOUL).benefit
    assert (benefit.monthly_amount_krw, benefit.deduction_krw, benefit.total_max_krw) == (
        80_000,
        120_000,
        960_000,
    )


def test_case_27_no_maintenance_fee() -> None:
    outcome = judge(make(lease__maintenance_fee_krw=None))
    assert policy(outcome, SEOUL).eligibility_status is EligibilityStatus.ELIGIBLE
    assert policy(outcome, SEOUL).benefit is not None  # 지원액은 계산
    assert outcome.data.cost_comparisons == []  # 비교는 없음
    assert missing(outcome)[P.MAINTENANCE_FEE] == (
        RC_MAINTENANCE_FEE_UNKNOWN,
        [MOLIT.value, SEOUL.value],
    )


# ---------------------------------------------------------------------------
# 명세 12절 예시(M1 목업)와 같은 판정
# ---------------------------------------------------------------------------


def test_matches_m1_mock_example() -> None:
    """명세 12절 입력이면 목업과 같은 상태·reason code·수치가 나온다. 문구 차이는 보고서 참고."""
    mock = json.loads(MOCK_PATH.read_text(encoding="utf-8"))
    outcome = judge(make(**NO_ORIGIN))

    assert outcome.status == mock["status"]
    assert outcome.rule_version == mock["rule_version"]
    for mock_policy in mock["data"]["policies"]:
        p = policy(outcome, PolicyId(mock_policy["policy_id"]))
        assert p.policy_name == mock_policy["policy_name"]
        assert p.eligibility_status == mock_policy["eligibility_status"]
        assert str(p.apply.apply_url).rstrip("/") == mock_policy["apply"]["apply_url"]
        for mock_cond in mock_policy["conditions"]:
            c = cond(outcome, p.policy_id, ConditionId(mock_cond["condition_id"]))
            assert c.result == mock_cond["result"]
            assert c.reason_code == mock_cond["reason_code"]
            assert c.required_paths == mock_cond["required_paths"]
            assert c.safe_actual == mock_cond["safe_actual"]
            assert c.source.page == mock_cond["source"]["page"]
        got_notices = [n.code for n in p.notices]
        for mock_notice in mock_policy["notices"]:
            assert mock_notice["code"] in got_notices
        mock_benefit = mock_policy["benefit"]
        assert (p.benefit.model_dump() if p.benefit else None) == mock_benefit

    got_cmp = [c.model_dump(mode="json") for c in outcome.data.cost_comparisons]
    assert got_cmp == mock["data"]["cost_comparisons"]
    got_missing = [m.model_dump() for m in outcome.missing_fields]
    assert got_missing == mock["missing_fields"]
    assert outcome.calculation_codes == mock["basis"]["calculation_codes"]


# ---------------------------------------------------------------------------
# 집계·부족 정보·안내
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([PASS, PASS], EligibilityStatus.ELIGIBLE),
        ([PASS, UNKNOWN], EligibilityStatus.NEED_MORE_INFO),
        ([UNKNOWN, FAIL], EligibilityStatus.INELIGIBLE),  # FAIL 우선
        ([FAIL, PASS], EligibilityStatus.INELIGIBLE),
    ],
)
def test_aggregate_status(results, expected) -> None:
    assert aggregate_status(results) is expected


def test_empty_input_asks_without_failing() -> None:
    outcome = judge(PolicyConditions())
    assert outcome.status == "NEED_MORE_INFO"
    for pid in (MOLIT, SEOUL):
        p = policy(outcome, pid)
        assert p.eligibility_status is EligibilityStatus.NEED_MORE_INFO
        assert all(c.result is UNKNOWN for c in p.conditions)
    # 두 정책이 같은 이유로 묻는 값은 한 줄로 합치고 required_by에 둘 다
    entries = [
        (m.reason_code, m.required_by) for m in outcome.missing_fields if m.path == P.BIRTH_DATE
    ]
    assert ("POLICY_AGE_UNKNOWN", [MOLIT.value, SEOUL.value]) in entries
    # 이유가 다르면 따로 둔다: 국토부 원가구 면제(만 30세)도 생년월일이 필요
    assert ("POLICY_ORIGIN_UNKNOWN", [MOLIT.value]) in entries


def test_fields_not_affecting_result_are_not_asked() -> None:
    outcome = judge(make())
    paths = {m.path for m in outcome.missing_fields}
    assert P.MILITARY_SERVICE_MONTHS not in paths  # 1998년생
    assert P.SPOUSE_BIRTH_DATE not in paths  # 미혼


def test_fail_takes_priority_over_unknown() -> None:
    outcome = judge(make(lease__tenure_type="JEONSE", person__lives_with_parents=None))
    assert policy(outcome, SEOUL).eligibility_status is EligibilityStatus.INELIGIBLE
    assert policy(outcome, SEOUL).benefit is None
    assert outcome.status == "OK"


def test_unsupported_and_duplicate_policy_ids() -> None:
    outcome = judge(make(), policy_ids=[SEOUL, PolicyId.SH_YOUTH_PURCHASE_RENTAL, SEOUL])
    assert [p.policy_id for p in outcome.data.policies] == [
        SEOUL,
        PolicyId.SH_YOUTH_PURCHASE_RENTAL,
    ]
    sh = outcome.data.policies[1]
    assert sh.eligibility_status is EligibilityStatus.NOT_SUPPORTED
    assert (sh.conditions, sh.benefit, sh.apply) == ([], None, None)
    assert "NO_CONCURRENT_MOLIT_SEOUL" not in notice_codes(outcome, SEOUL)  # 한 정책만 요청


def test_no_concurrent_notice_when_both_open() -> None:
    outcome = judge(make())
    for pid in (MOLIT, SEOUL):
        assert "NO_CONCURRENT_MOLIT_SEOUL" in notice_codes(outcome, pid)

    one_failed = judge(make(person__birth_date="1988-06-01"))  # 국토부만 FAIL
    assert "NO_CONCURRENT_MOLIT_SEOUL" not in notice_codes(one_failed, SEOUL)


def test_always_notices_and_order() -> None:
    outcome = judge(make())
    assert notice_codes(outcome, SEOUL)[-3:] == [
        "RULE_YEAR_2026",
        "SELF_CHECK_RESIDENT_REGISTRATION",
        "SELF_CHECK_FOREIGNER",
    ]
    assert "SELF_CHECK_SUBLEASE_SHARED_ROOM" in notice_codes(outcome, MOLIT)
    assert notice_codes(outcome, SEOUL)[0] == "SEOUL_LOTTERY"


def test_unknown_co_tenant_is_assumed_single() -> None:
    outcome = judge(make(lease__co_tenant_count=None))
    assert [(a.path, a.value, a.reason_code) for a in outcome.assumptions] == [
        (P.CO_TENANT_COUNT, 1, "ASSUMED_SINGLE_TENANT")
    ]
    assert "ASSUMED_SINGLE_TENANT" in notice_codes(outcome, SEOUL)
    assert P.CO_TENANT_COUNT not in missing(outcome)  # 가정으로 두고 묻지 않는다


def test_seoul_income_below_min_points_to_molit() -> None:
    outcome = judge(make(income__insured_household_monthly_krw=1_000_000))
    assert "SEOUL_INCOME_BELOW_MIN_SEE_MOLIT" in notice_codes(outcome, SEOUL)


def test_seoul_dependent_unknown() -> None:
    outcome = judge(make(income__health_insurance_dependent=None))
    c = cond(outcome, SEOUL, ConditionId.INCOME)
    assert (c.result, c.reason_code) == (UNKNOWN, "POLICY_INCOME_UNKNOWN")
    assert P.INSURANCE_DEPENDENT in missing(outcome)


def test_seoul_military_zero_months_fails() -> None:
    outcome = judge(make(person__birth_date="1985-06-01", person__military_service_months=0))
    assert cond(outcome, SEOUL, ConditionId.AGE).result is FAIL


@pytest.mark.parametrize(
    ("changes", "expected", "reason"),
    [
        ({}, PASS, "POLICY_HOUSEHOLD_TYPE_SINGLE"),
        ({"person__has_children": True}, PASS, "POLICY_HOUSEHOLD_TYPE_SINGLE_PARENT"),
        (
            {"person__marital_status": "MARRIED", "person__spouse_birth_date": "1997-01-01"},
            PASS,
            "POLICY_HOUSEHOLD_TYPE_NEWLYWED",
        ),
        (
            {"person__marital_status": "MARRIED", "person__spouse_birth_date": "1980-01-01"},
            FAIL,
            "POLICY_HOUSEHOLD_TYPE_NOT_MATCHED",
        ),
        ({"person__marital_status": "MARRIED"}, UNKNOWN, "POLICY_HOUSEHOLD_TYPE_UNKNOWN"),
    ],
)
def test_seoul_household_type(changes, expected, reason) -> None:
    outcome = judge(make(**changes))
    c = cond(outcome, SEOUL, ConditionId.HOUSEHOLD_TYPE)
    assert (c.result, c.reason_code) == (expected, reason)


def test_single_parent_notice() -> None:
    outcome = judge(make(person__has_children=True))
    assert "SINGLE_PARENT_CERTIFICATE" in notice_codes(outcome, SEOUL)


def test_molit_spouse_landlord_is_unknown_but_not_asked() -> None:
    """설계서 8.3절 1번(미결). 값은 이미 받았으므로 missing_fields에 넣지 않는다."""
    outcome = judge(make(lease__landlord_relation="SPOUSE"))
    assert cond(outcome, MOLIT, ConditionId.LANDLORD_RELATION).result is UNKNOWN
    assert cond(outcome, SEOUL, ConditionId.LANDLORD_RELATION).result is FAIL
    assert P.LANDLORD_RELATION not in missing(outcome)


def test_molit_relative_contract_holder_passes_with_notice() -> None:
    outcome = judge(make(lease__contract_holder="RELATIVE_WITHIN_2ND_DEGREE"))
    c = cond(outcome, MOLIT, ConditionId.CONTRACT_HOLDER)
    assert (c.result, c.reason_code) == (PASS, "POLICY_CONTRACT_HOLDER_RELATIVE_ALLOWED")
    assert "CONTRACT_HOLDER_RELATIVE_PROOF" in notice_codes(outcome, MOLIT)
    assert cond(outcome, SEOUL, ConditionId.CONTRACT_HOLDER).result is FAIL


def test_origin_exceeded_but_exemption_unknown_asks_exemption() -> None:
    outcome = judge(
        make(**AGE_27, person__marital_status=None, origin_household__total_assets_krw=500_000_000)
    )
    c = cond(outcome, MOLIT, ConditionId.ORIGIN_HOUSEHOLD)
    assert (c.result, c.reason_code) == (UNKNOWN, "POLICY_ORIGIN_UNKNOWN")
    assert P.MARITAL_STATUS in missing(outcome)


def test_molit_benefit_needs_housing_benefit_for_recipient() -> None:
    outcome = judge(make(benefit__basic_livelihood_recipient=True))
    assert policy(outcome, MOLIT).eligibility_status is EligibilityStatus.ELIGIBLE
    assert policy(outcome, MOLIT).benefit is None
    assert missing(outcome)[P.HOUSING_BENEFIT_RENT] == (
        RC_HOUSING_BENEFIT_DEDUCTION_UNKNOWN,
        [MOLIT.value],
    )


def test_molit_benefit_needs_rent() -> None:
    outcome = judge(make(lease__monthly_rent_krw=None), policy_ids=[MOLIT])
    assert policy(outcome, MOLIT).eligibility_status is EligibilityStatus.ELIGIBLE
    assert policy(outcome, MOLIT).benefit is None
    assert missing(outcome)[P.MONTHLY_RENT] == (RC_BENEFIT_RENT_UNKNOWN, [MOLIT.value])


def test_sensitive_values_are_not_in_safe_actual() -> None:
    """소득·재산 원값은 safe_actual에 넣지 않는다(명세 6.2·11절)."""
    outcome = judge(make())
    sensitive = {
        ConditionId.INCOME,
        ConditionId.ASSET,
        ConditionId.CAR_VALUE,
        ConditionId.ORIGIN_HOUSEHOLD,
    }
    for p in outcome.data.policies:
        for c in p.conditions:
            if c.condition_id in sensitive and c.safe_actual is not None:
                assert not any(ch.isdigit() for ch in c.safe_actual)


def test_sources_and_rule_version() -> None:
    outcome = judge(make())
    assert [s.source_id for s in outcome.sources] == ["SRC_MOLIT_2026", "SRC_SEOUL_2026"]
    assert outcome.rule_version == "policy-rules-2026.1"
    assert all(p.rule_version == outcome.rule_version for p in outcome.data.policies)
    assert outcome.calculation_codes == [
        "MOLIT_RENT_SUPPORT_V1",
        "SEOUL_RENT_SUPPORT_V1",
        "HOUSING_COST_COMPARE_V1",
    ]


def test_same_input_same_result() -> None:
    assert judge(make()) == judge(make())


@pytest.mark.parametrize(
    ("amount", "text"),
    [(10_000_000, "1,000만 원"), (500_000, "50만 원"), (555_555, "555,555원"), (0, "0원")],
)
def test_won_format(amount: int, text: str) -> None:
    assert won(amount) == text
