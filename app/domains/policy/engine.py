"""정책 판정 엔진. (ai #51, 담당: 용현)

기준: jipge-docs design/집게-정책-판정-설계서-v1.0.md 3·4·6절,
docs/tools/policy_judge_eligibility.md v0.2.

- 조건마다 PASS/FAIL/UNKNOWN을 정하고, FAIL 우선으로 정책 상태를 집계한다(설계서 3절).
- 기준값·문구·근거는 규칙 파일(policy-rules-*.yaml)에서만 읽는다. 이 파일에는 판정 순서와 식만 둔다.
- 외부 호출, DB, LLM을 쓰지 않는 순수 함수다. 같은 입력·같은 규칙 버전이면 결과가 같다.
- `missing_fields`에는 그 값이 없어서 UNKNOWN이 된 경로만 넣는다(명세 4.6절).
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from app.domains.policy.rules import load_rule_set
from app.domains.policy.rules.models import MolitRules, PolicyRuleSet, SeoulRules
from app.domains.policy.schemas import (
    ApplyInfo,
    Assumption,
    BenefitEstimate,
    ConditionId,
    ConditionOutcome,
    ConditionResult,
    ContractHolder,
    EligibilityStatus,
    HousingCostComparison,
    LandlordRelation,
    MaritalStatus,
    MissingField,
    PolicyConditions,
    PolicyEligibility,
    PolicyId,
    PolicyJudgeData,
    PolicyJudgeOutcome,
    PolicyNotice,
    SourceRef,
    TenureType,
)

PASS, FAIL, UNKNOWN = ConditionOutcome.PASS, ConditionOutcome.FAIL, ConditionOutcome.UNKNOWN


class Path:
    """Tool 입력이 오는 state 경로 (명세 4절). missing_fields·required_paths에 쓴다."""

    BIRTH_DATE = "conditions.person.birthDate"
    LIVES_WITH_PARENTS = "conditions.person.livesWithParents"
    MARITAL_STATUS = "conditions.person.maritalStatus"
    HAS_CHILDREN = "conditions.person.hasChildren"
    SPOUSE_BIRTH_DATE = "conditions.person.spouseBirthDate"
    MILITARY_SERVICE_MONTHS = "conditions.person.militaryServiceMonths"
    HOUSEHOLD_SIZE = "conditions.household.size"
    HOUSEHOLD_INCOME = "conditions.income.householdMonthlyKrw"
    INSURANCE_DEPENDENT = "conditions.income.healthInsuranceDependent"
    INSURED_SIZE = "conditions.income.insuredHouseholdSize"
    INSURED_INCOME = "conditions.income.insuredHouseholdMonthlyKrw"
    ORIGIN_SIZE = "conditions.originHousehold.size"
    ORIGIN_INCOME = "conditions.originHousehold.monthlyIncomeKrw"
    ORIGIN_ASSETS = "conditions.originHousehold.totalAssetsKrw"
    ASSET_GENERAL = "conditions.asset.generalKrw"
    ASSET_CAR = "conditions.asset.carValueKrw"
    ASSET_DEPOSIT_LOAN = "conditions.asset.depositLoanKrw"
    OWNS_HOME = "conditions.asset.ownsHome"
    OWNS_OFFICETEL = "conditions.asset.ownsResidentialOfficetel"
    SIGUNGU_CODE = "conditions.lease.sigunguCode"
    TENURE_TYPE = "conditions.lease.tenureType"
    IS_PUBLIC_RENTAL = "conditions.lease.isPublicRental"
    DEPOSIT = "conditions.lease.depositKrw"
    MONTHLY_RENT = "conditions.lease.monthlyRentKrw"
    MAINTENANCE_FEE = "conditions.lease.maintenanceFeeKrw"
    CO_TENANT_COUNT = "conditions.lease.coTenantCount"
    LANDLORD_RELATION = "conditions.lease.landlordRelation"
    CONTRACT_HOLDER = "conditions.lease.contractHolder"
    BASIC_LIVELIHOOD = "conditions.benefit.basicLivelihoodRecipient"
    HOUSING_BENEFIT_RENT = "conditions.benefit.housingBenefitRentKrw"
    SEOUL_HOUSING_VOUCHER = "conditions.benefit.seoulHousingVoucherKrw"
    CURRENT_PROGRAMS = "conditions.benefit.currentPrograms"
    PAST_PROGRAMS = "conditions.benefit.pastPrograms"


SUPPORTED_POLICIES = (PolicyId.MOLIT_YOUTH_MONTHLY_RENT, PolicyId.SEOUL_YOUTH_MONTHLY_RENT)
# 규칙이 없는 정책의 표시명 (명세 3절). 요청하면 NOT_SUPPORTED로 돌려준다.
UNSUPPORTED_POLICY_NAMES = {
    PolicyId.SH_YOUTH_PURCHASE_RENTAL: "SH 청년 매입임대",
    PolicyId.YOUTH_SAFE_HOUSING: "청년안심주택",
}
COST_COMPARE_CODE = "HOUSING_COST_COMPARE_V1"  # 명세 6.3절

# 조건 판정 밖에서 생기는 부족 정보의 reason code.
# 설계서 4.8절·7절 27번이 "묻는다"고만 하고 코드를 정하지 않아 임시로 붙였다. 문서 반영 필요.
RC_BENEFIT_RENT_UNKNOWN = "POLICY_BENEFIT_RENT_UNKNOWN"
RC_HOUSING_BENEFIT_DEDUCTION_UNKNOWN = "POLICY_HOUSING_BENEFIT_DEDUCTION_UNKNOWN"
RC_MAINTENANCE_FEE_UNKNOWN = "POLICY_MAINTENANCE_FEE_UNKNOWN"
ASSUMED_SINGLE_TENANT = "ASSUMED_SINGLE_TENANT"

# 설계서 6절 "항상" 붙이는 안내
ALWAYS_NOTICES: dict[PolicyId, tuple[str, ...]] = {
    PolicyId.MOLIT_YOUTH_MONTHLY_RENT: (
        "RULE_YEAR_2026",
        "SELF_CHECK_RESIDENT_REGISTRATION",
        "SELF_CHECK_SUBLEASE_SHARED_ROOM",
    ),
    PolicyId.SEOUL_YOUTH_MONTHLY_RENT: (
        "RULE_YEAR_2026",
        "SELF_CHECK_RESIDENT_REGISTRATION",
        "SELF_CHECK_FOREIGNER",
    ),
}

LANDLORD_LABELS = {
    LandlordRelation.NONE: "관계 없음",
    LandlordRelation.PARENT: "부모",
    LandlordRelation.SPOUSE: "배우자",
    LandlordRelation.OTHER_WITHIN_2ND_DEGREE: "2촌 이내 친족",
}
CONTRACT_HOLDER_LABELS = {
    ContractHolder.SELF: "본인",
    ContractHolder.RELATIVE_WITHIN_2ND_DEGREE: "2촌 이내 친족",
    ContractHolder.OTHER: "그 밖의 사람",
}


# ---------------------------------------------------------------------------
# 계산 도구
# ---------------------------------------------------------------------------


def floor_krw(value: Decimal) -> int:
    """원 단위 내림(설계서 4.1절)."""
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def age_on(birth_date: date, on: date) -> int:
    """만 나이."""
    before_birthday = (on.month, on.day) < (birth_date.month, birth_date.day)
    return on.year - birth_date.year - int(before_birthday)


def evaluated_income(monthly_krw: int, deduction_rate: Decimal) -> int:
    """국토부 소득평가액 = floor(소득 × (1 − 공제율)) (설계서 4.2·4.4절)."""
    return floor_krw(Decimal(monthly_krw) * (Decimal(1) - deduction_rate))


def converted_rent(deposit: int, rent: int, rate: Decimal, unit: int) -> int:
    """서울 환산 합계 = floor((보증금 × 환산율 ÷ 12 + 월세) / 단위) × 단위 (설계서 4.5절)."""
    total = Decimal(deposit) * rate / Decimal(12) + Decimal(rent)
    return floor_krw(total / Decimal(unit)) * unit


def won(amount: int) -> str:
    """표시용 금액. 만 원 단위로 떨어지면 '1,000만 원', 아니면 '555,555원'."""
    if amount and amount % 10_000 == 0:
        return f"{amount // 10_000:,}만 원"
    return f"{amount:,}원"


def _nulls(*pairs: tuple[str, object]) -> tuple[str, ...]:
    return tuple(path for path, value in pairs if value is None)


# ---------------------------------------------------------------------------
# 조건 판정
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """조건 하나의 판정. 규칙 파일의 기준 문구·근거는 조립할 때 붙인다."""

    result: ConditionOutcome
    reason_code: str
    required_paths: tuple[str, ...]
    safe_actual: str | None = None
    missing: tuple[str, ...] = ()  # UNKNOWN의 원인이 된 경로
    notices: tuple[str, ...] = ()
    used_lease_share: bool = False  # 공동임차 분담액을 썼는지(ASSUMED_SINGLE_TENANT 판단용)


@dataclass(frozen=True)
class Context:
    rule_set: PolicyRuleSet
    evaluation_date: date
    co_tenants: int  # 공동임차인 수. 모르면 1
    assumed_single_tenant: bool  # co_tenant_count가 None이라 1로 놓았는지

    def share(self, amount: int) -> int:
        """공동임차 분담액 = floor(금액 ÷ 인원) (설계서 4.1절)."""
        return amount // self.co_tenants


def _unknown(
    reason: str,
    paths: tuple[str, ...],
    missing: tuple[str, ...],
    *,
    safe_actual: str | None = None,
    notices: tuple[str, ...] = (),
    used_lease_share: bool = False,
) -> Check:
    return Check(UNKNOWN, reason, paths, safe_actual, missing, notices, used_lease_share)


# --- 공통 -------------------------------------------------------------------


def _living_independently(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.LIVES_WITH_PARENTS,)
    value = c.person.lives_with_parents
    if value is None:
        return _unknown("POLICY_LIVING_ARRANGEMENT_UNKNOWN", paths, paths)
    if value:
        return Check(FAIL, "POLICY_LIVING_WITH_PARENTS", paths, "부모와 함께 거주")
    return Check(PASS, "POLICY_LIVING_INDEPENDENTLY", paths, "부모와 따로 거주")


def _tenure(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.TENURE_TYPE,)
    value = c.lease.tenure_type
    if value is None:
        return _unknown("POLICY_TENURE_UNKNOWN", paths, paths)
    if value is TenureType.JEONSE:
        return Check(FAIL, "POLICY_TENURE_JEONSE", paths, "전세")
    return Check(PASS, "POLICY_TENURE_MONTHLY_RENT", paths, "월세")


def _public_rental(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.IS_PUBLIC_RENTAL,)
    value = c.lease.is_public_rental
    if value is None:
        return _unknown("POLICY_PUBLIC_RENTAL_UNKNOWN", paths, paths)
    if value:
        return Check(FAIL, "POLICY_PUBLIC_RENTAL_RESIDENT", paths, "공공임대 거주")
    return Check(PASS, "POLICY_NOT_PUBLIC_RENTAL", paths, "공공임대 아님")


def _duplicate_benefit(c: PolicyConditions, r: MolitRules | SeoulRules, _ctx) -> Check:
    """중복 수혜 (설계서 3.1·3.2절). 받는 중이면 DUPLICATE, 이력 제한이면 PAST_BENEFIT_LIMIT."""
    paths = (Path.CURRENT_PROGRAMS, Path.PAST_PROGRAMS)
    current, past = c.benefit.current_programs, c.benefit.past_programs
    if current is not None and set(current) & set(r.duplicate_current_programs):
        return Check(FAIL, "POLICY_DUPLICATE_BENEFIT", paths, "다른 월세 지원 받는 중")
    if past is not None and set(past) & set(r.duplicate_past_programs):
        return Check(FAIL, "POLICY_PAST_BENEFIT_LIMIT", paths, "수혜 이력 있음")
    if current is None or past is None:
        missing = _nulls((Path.CURRENT_PROGRAMS, current), (Path.PAST_PROGRAMS, past))
        return _unknown("POLICY_BENEFIT_HISTORY_UNKNOWN", paths, missing)
    return Check(PASS, "POLICY_NO_DUPLICATE_BENEFIT", paths, "해당 없음")


# --- 국토부 (설계서 3.1절) ----------------------------------------------------


def _molit_age(c: PolicyConditions, r: MolitRules, _ctx) -> Check:
    paths = (Path.BIRTH_DATE,)
    birth = c.person.birth_date
    if birth is None:
        return _unknown("POLICY_AGE_UNKNOWN", paths, paths)
    actual = f"{birth.year}년생"
    if r.birth_year.min <= birth.year <= r.birth_year.max:
        return Check(PASS, "POLICY_AGE_WITHIN_RANGE", paths, actual)
    return Check(FAIL, "POLICY_AGE_OUT_OF_RANGE", paths, actual)


def _molit_landlord(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.LANDLORD_RELATION,)
    value = c.lease.landlord_relation
    if value is None:
        return _unknown("POLICY_LANDLORD_UNKNOWN", paths, paths)
    actual = LANDLORD_LABELS[value]
    if value is LandlordRelation.NONE:
        return Check(PASS, "POLICY_LANDLORD_NOT_RELATED", paths, actual)
    if value is LandlordRelation.SPOUSE:
        # 설계서 8.3절 1번 미결. 값은 알고 있으므로 다시 묻지 않는다(missing 없음).
        return _unknown("POLICY_LANDLORD_UNKNOWN", paths, (), safe_actual=actual)
    return Check(FAIL, "POLICY_LANDLORD_RELATED", paths, actual)


def _molit_contract_holder(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.CONTRACT_HOLDER,)
    value = c.lease.contract_holder
    if value is None:
        return _unknown("POLICY_CONTRACT_HOLDER_UNKNOWN", paths, paths)
    actual = CONTRACT_HOLDER_LABELS[value]
    if value is ContractHolder.SELF:
        return Check(PASS, "POLICY_CONTRACT_HOLDER_SELF", paths, actual)
    if value is ContractHolder.RELATIVE_WITHIN_2ND_DEGREE:
        return Check(
            PASS,
            "POLICY_CONTRACT_HOLDER_RELATIVE_ALLOWED",
            paths,
            actual,
            notices=("CONTRACT_HOLDER_RELATIVE_PROOF",),
        )
    return Check(FAIL, "POLICY_CONTRACT_HOLDER_NOT_ALLOWED", paths, actual)


def _molit_home(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.OWNS_HOME,)
    value = c.asset.owns_home
    if value is None:
        return _unknown("POLICY_HOME_OWNERSHIP_UNKNOWN", paths, paths)
    if value:
        return Check(FAIL, "POLICY_HOME_OWNED", paths, "주택 소유")
    return Check(PASS, "POLICY_NO_HOME", paths, "무주택")


def _molit_income(c: PolicyConditions, r: MolitRules, ctx: Context) -> Check:
    paths = (Path.HOUSEHOLD_SIZE, Path.HOUSEHOLD_INCOME)
    size, income = c.household.size, c.income.household_monthly_krw
    if size is None or income is None:
        missing = _nulls((Path.HOUSEHOLD_SIZE, size), (Path.HOUSEHOLD_INCOME, income))
        return _unknown("POLICY_INCOME_UNKNOWN", paths, missing)
    limit = ctx.rule_set.median_income_krw(r.income_max_pct, size)
    notices = ("MOLIT_INCOME_ESTIMATE",)
    if evaluated_income(income, r.income_deduction_rate) <= limit:
        return Check(PASS, "POLICY_INCOME_WITHIN_RANGE", paths, "기준 이하", notices=notices)
    return Check(FAIL, "POLICY_INCOME_ABOVE_MAX", paths, "기준 초과", notices=notices)


def _molit_asset(c: PolicyConditions, r: MolitRules, _ctx) -> Check:
    """총재산가액 = 일반재산 + 차량 − 보증금 대출 (설계서 4.3절).

    대출 잔액을 모르면 0으로 놓고 계산한다. 그래도 PASS면 PASS, 넘으면 대출 잔액을 묻는다.
    """
    paths = (Path.ASSET_GENERAL, Path.ASSET_CAR, Path.ASSET_DEPOSIT_LOAN)
    general, car, loan = c.asset.general_krw, c.asset.car_value_krw, c.asset.deposit_loan_krw
    if general is None or car is None:
        missing = _nulls((Path.ASSET_GENERAL, general), (Path.ASSET_CAR, car))
        return _unknown("POLICY_ASSET_UNKNOWN", paths, missing)
    total = general + car - (loan or 0)
    if total <= r.asset_max_krw:
        return Check(PASS, "POLICY_ASSET_WITHIN_LIMIT", paths, "기준 이하")
    if loan is None:
        return _unknown("POLICY_ASSET_UNKNOWN", paths, (Path.ASSET_DEPOSIT_LOAN,))
    return Check(FAIL, "POLICY_ASSET_LIMIT_EXCEEDED", paths, "기준 초과")


def _origin_exemption_candidates(c: PolicyConditions) -> tuple[str, ...]:
    """면제 ①~③을 아직 판단할 수 없게 만드는 빈 값."""
    person = c.person
    missing = []
    if person.birth_date is None:
        missing.append(Path.BIRTH_DATE)
    if person.marital_status is None:
        missing.append(Path.MARITAL_STATUS)
    if person.marital_status in (None, MaritalStatus.NEVER_MARRIED) and person.has_children is None:
        missing.append(Path.HAS_CHILDREN)
    return tuple(missing)


def _molit_origin_household(c: PolicyConditions, r: MolitRules, ctx: Context) -> Check:
    """국토부 원가구 (설계서 4.4절). 면제 → 원가구 기준 → 정보 없음 순서."""
    rule = r.origin_household
    person, origin = c.person, c.origin_household
    exempt_paths = (Path.BIRTH_DATE, Path.MARITAL_STATUS, Path.HAS_CHILDREN)
    origin_paths = (Path.ORIGIN_SIZE, Path.ORIGIN_INCOME, Path.ORIGIN_ASSETS)

    # 1. 면제 ①~③
    age = None if person.birth_date is None else age_on(person.birth_date, ctx.evaluation_date)
    exempt = (
        (age is not None and age >= rule.exempt_age)
        or person.marital_status in (MaritalStatus.MARRIED, MaritalStatus.PREVIOUSLY_MARRIED)
        or (person.marital_status is MaritalStatus.NEVER_MARRIED and person.has_children is True)
    )
    if exempt:
        return Check(PASS, "POLICY_ORIGIN_EXEMPT", exempt_paths, "면제 대상")

    undecided = _origin_exemption_candidates(c)
    paths = origin_paths + undecided

    # 2. 원가구 기준. 하나라도 넘으면 FAIL(면제 여부를 모르면 면제 정보를 묻는다)
    size, income, assets = origin.size, origin.monthly_income_krw, origin.total_assets_krw
    over_income = (
        size is not None
        and income is not None
        and evaluated_income(income, r.income_deduction_rate)
        > ctx.rule_set.median_income_krw(rule.income_max_pct, size)
    )
    over_assets = assets is not None and assets > rule.asset_max_krw
    if over_income or over_assets:
        if undecided:
            return _unknown("POLICY_ORIGIN_UNKNOWN", paths, undecided)
        return Check(FAIL, "POLICY_ORIGIN_LIMIT_EXCEEDED", paths, "기준 초과")
    if size is not None and income is not None and assets is not None:
        return Check(PASS, "POLICY_ORIGIN_WITHIN_LIMIT", paths, "기준 이하")

    # 3. 원가구 정보 없음
    missing = undecided + _nulls(
        (Path.ORIGIN_SIZE, size), (Path.ORIGIN_INCOME, income), (Path.ORIGIN_ASSETS, assets)
    )
    young_size, young_income = c.household.size, c.income.household_monthly_krw
    if (
        young_size is not None
        and young_income is not None
        and evaluated_income(young_income, r.income_deduction_rate)
        >= ctx.rule_set.median_income_krw(rule.local_approval_min_pct, young_size)
    ):
        return _unknown(
            "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL",
            paths,
            missing,
            notices=("ORIGIN_EXEMPTION_LOCAL_APPROVAL",),
        )
    return _unknown("POLICY_ORIGIN_UNKNOWN", paths, missing)


# --- 서울 (설계서 3.2절) ------------------------------------------------------


def _seoul_age(c: PolicyConditions, r: SeoulRules, _ctx) -> Check:
    """출생연도 + 제대군인 연장 (설계서 4.6절)."""
    birth = c.person.birth_date
    if birth is None:
        return _unknown("POLICY_AGE_UNKNOWN", (Path.BIRTH_DATE,), (Path.BIRTH_DATE,))
    year, actual = birth.year, f"{birth.year}년생"
    if r.birth_year.min <= year <= r.birth_year.max:
        return Check(PASS, "POLICY_AGE_WITHIN_RANGE", (Path.BIRTH_DATE,), actual)
    lowest = min((e.birth_year_min for e in r.military_extension), default=r.birth_year.min)
    if year > r.birth_year.max or year < lowest:
        return Check(FAIL, "POLICY_AGE_OUT_OF_RANGE", (Path.BIRTH_DATE,), actual)

    paths = (Path.BIRTH_DATE, Path.MILITARY_SERVICE_MONTHS)
    months = c.person.military_service_months
    if months is None:
        return _unknown("POLICY_MILITARY_SERVICE_UNKNOWN", paths, (Path.MILITARY_SERVICE_MONTHS,))
    allowed_min = next(
        (e.birth_year_min for e in r.military_extension if months >= e.min_months),
        r.birth_year.min,
    )
    if year >= allowed_min:
        return Check(
            PASS,
            "POLICY_AGE_EXTENDED_BY_MILITARY",
            paths,
            actual,
            notices=("MILITARY_CERTIFICATE",),
        )
    return Check(FAIL, "POLICY_AGE_OUT_OF_RANGE", paths, actual)


def _seoul_region(c: PolicyConditions, r: SeoulRules, _ctx) -> Check:
    paths = (Path.SIGUNGU_CODE,)
    code = c.lease.sigungu_code
    if code is None:
        return _unknown("POLICY_REGION_UNKNOWN", paths, paths)
    if code.startswith(r.sido_code_prefix):
        return Check(PASS, "POLICY_REGION_MATCHED", paths, "서울")
    return Check(FAIL, "POLICY_REGION_NOT_MATCHED", paths, "서울 외 지역")


def _seoul_household_type(c: PolicyConditions, r: SeoulRules, _ctx) -> Check:
    """1인 가구·신혼부부·한부모 (설계서 4.7절)."""
    person = c.person
    status, children = person.marital_status, person.has_children
    base = (Path.MARITAL_STATUS, Path.HAS_CHILDREN)
    if status is None:
        missing = _nulls((Path.MARITAL_STATUS, status), (Path.HAS_CHILDREN, children))
        return _unknown("POLICY_HOUSEHOLD_TYPE_UNKNOWN", base, missing)

    if status is MaritalStatus.MARRIED:
        paths = base + (Path.SPOUSE_BIRTH_DATE,)
        if children is True:
            return Check(FAIL, "POLICY_HOUSEHOLD_TYPE_NOT_MATCHED", paths, "기혼, 자녀 있음")
        spouse = person.spouse_birth_date
        spouse_ok = None if spouse is None else r.birth_year.min <= spouse.year <= r.birth_year.max
        if spouse_ok is False:
            return Check(
                FAIL, "POLICY_HOUSEHOLD_TYPE_NOT_MATCHED", paths, "기혼, 배우자 연령 기준 밖"
            )
        if children is None or spouse_ok is None:
            missing = _nulls((Path.HAS_CHILDREN, children), (Path.SPOUSE_BIRTH_DATE, spouse))
            return _unknown("POLICY_HOUSEHOLD_TYPE_UNKNOWN", paths, missing)
        return Check(PASS, "POLICY_HOUSEHOLD_TYPE_NEWLYWED", paths, "신혼부부")

    if children is None:
        return _unknown("POLICY_HOUSEHOLD_TYPE_UNKNOWN", base, (Path.HAS_CHILDREN,))
    if children:
        return Check(
            PASS,
            "POLICY_HOUSEHOLD_TYPE_SINGLE_PARENT",
            base,
            "한부모",
            notices=("SINGLE_PARENT_CERTIFICATE",),
        )
    return Check(PASS, "POLICY_HOUSEHOLD_TYPE_SINGLE", base, "1인 가구")


def _seoul_rent_limit(c: PolicyConditions, r: SeoulRules, ctx: Context) -> Check:
    """보증금·월세 상한 (설계서 4.5절). 금액은 공동임차 분담액."""
    rule = r.rent_limit
    paths = (Path.DEPOSIT, Path.MONTHLY_RENT)
    deposit_raw, rent_raw = c.lease.deposit_krw, c.lease.monthly_rent_krw
    deposit = None if deposit_raw is None else ctx.share(deposit_raw)
    rent = None if rent_raw is None else ctx.share(rent_raw)
    used = deposit is not None or rent is not None

    if deposit is not None and deposit > rule.deposit_max_krw:
        actual = f"보증금 {won(deposit)}" + ("" if rent is None else f" / 월세 {won(rent)}")
        return Check(FAIL, "POLICY_RENT_LIMIT_EXCEEDED", paths, actual, used_lease_share=used)
    if deposit is None or rent is None:
        missing = _nulls((Path.DEPOSIT, deposit_raw), (Path.MONTHLY_RENT, rent_raw))
        return _unknown("POLICY_RENT_UNKNOWN", paths, missing, used_lease_share=used)

    actual = f"보증금 {won(deposit)} / 월세 {won(rent)}"
    if rent <= rule.rent_max_krw:
        return Check(PASS, "POLICY_RENT_WITHIN_LIMIT", paths, actual, used_lease_share=True)
    total = converted_rent(deposit, rent, rule.conversion_rate, rule.truncate_unit_krw)
    if total <= rule.converted_max_krw:
        return Check(
            PASS, "POLICY_RENT_WITHIN_CONVERTED_LIMIT", paths, actual, used_lease_share=True
        )
    return Check(FAIL, "POLICY_RENT_LIMIT_EXCEEDED", paths, actual, used_lease_share=True)


def _seoul_landlord(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.LANDLORD_RELATION,)
    value = c.lease.landlord_relation
    if value is None:
        return _unknown("POLICY_LANDLORD_UNKNOWN", paths, paths)
    actual = LANDLORD_LABELS[value]
    if value in (LandlordRelation.PARENT, LandlordRelation.SPOUSE):
        return Check(FAIL, "POLICY_LANDLORD_RELATED", paths, actual)
    return Check(PASS, "POLICY_LANDLORD_NOT_RELATED", paths, actual)


def _seoul_contract_holder(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.CONTRACT_HOLDER,)
    value = c.lease.contract_holder
    if value is None:
        return _unknown("POLICY_CONTRACT_HOLDER_UNKNOWN", paths, paths)
    actual = CONTRACT_HOLDER_LABELS[value]
    if value is ContractHolder.SELF:
        return Check(PASS, "POLICY_CONTRACT_HOLDER_SELF", paths, actual)
    return Check(FAIL, "POLICY_CONTRACT_HOLDER_NOT_ALLOWED", paths, actual)


def _seoul_home(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.OWNS_HOME, Path.OWNS_OFFICETEL)
    home, officetel = c.asset.owns_home, c.asset.owns_residential_officetel
    if home:
        return Check(FAIL, "POLICY_HOME_OWNED", paths, "주택 소유")
    if officetel:
        return Check(FAIL, "POLICY_HOME_OWNED", paths, "주거용 오피스텔 소유")
    if home is None or officetel is None:
        missing = _nulls((Path.OWNS_HOME, home), (Path.OWNS_OFFICETEL, officetel))
        return _unknown("POLICY_HOME_OWNERSHIP_UNKNOWN", paths, missing)
    return Check(PASS, "POLICY_NO_HOME", paths, "무주택")


def _seoul_income(c: PolicyConditions, r: SeoulRules, ctx: Context) -> Check:
    """건강보험 기준 가구 소득, 중위 48% 초과 ~ 150% 이하 (설계서 4.2절)."""
    income = c.income
    paths = (Path.INSURANCE_DEPENDENT, Path.INSURED_SIZE, Path.INSURED_INCOME)
    dependent = income.health_insurance_dependent
    size, amount = income.insured_household_size, income.insured_household_monthly_krw
    if dependent is None or size is None or amount is None:
        missing = _nulls(
            (Path.INSURANCE_DEPENDENT, dependent),
            (Path.INSURED_SIZE, size),
            (Path.INSURED_INCOME, amount),
        )
        return _unknown("POLICY_INCOME_UNKNOWN", paths, missing)
    if amount <= ctx.rule_set.median_income_krw(r.income_min_pct, size):
        return Check(
            FAIL,
            "POLICY_INCOME_BELOW_MIN",
            paths,
            "기준 하한 이하",
            notices=("SEOUL_INCOME_BELOW_MIN_SEE_MOLIT",),
        )
    if amount > ctx.rule_set.median_income_krw(r.income_max_pct, size):
        return Check(FAIL, "POLICY_INCOME_ABOVE_MAX", paths, "기준 초과")
    return Check(PASS, "POLICY_INCOME_WITHIN_RANGE", paths, "기준 범위 안")


def _seoul_asset(c: PolicyConditions, r: SeoulRules, _ctx) -> Check:
    """본인 일반재산 + 차량가액, 부채 차감 없음 (설계서 4.3절)."""
    paths = (Path.ASSET_GENERAL, Path.ASSET_CAR)
    general, car = c.asset.general_krw, c.asset.car_value_krw
    if general is None or car is None:
        missing = _nulls((Path.ASSET_GENERAL, general), (Path.ASSET_CAR, car))
        return _unknown("POLICY_ASSET_UNKNOWN", paths, missing)
    if general + car <= r.asset_max_krw:
        return Check(PASS, "POLICY_ASSET_WITHIN_LIMIT", paths, "기준 이하")
    return Check(FAIL, "POLICY_ASSET_LIMIT_EXCEEDED", paths, "기준 초과")


def _seoul_car(c: PolicyConditions, r: SeoulRules, _ctx) -> Check:
    paths = (Path.ASSET_CAR,)
    car = c.asset.car_value_krw
    if car is None:
        return _unknown("POLICY_CAR_UNKNOWN", paths, paths)
    if car < r.car_value_max_krw:
        return Check(PASS, "POLICY_CAR_WITHIN_LIMIT", paths, "기준 미만")
    return Check(FAIL, "POLICY_CAR_LIMIT_EXCEEDED", paths, "기준 이상")


def _seoul_basic_livelihood(c: PolicyConditions, _r, _ctx) -> Check:
    paths = (Path.BASIC_LIVELIHOOD,)
    value = c.benefit.basic_livelihood_recipient
    if value is None:
        return _unknown("POLICY_BASIC_LIVELIHOOD_UNKNOWN", paths, paths)
    if value:
        return Check(FAIL, "POLICY_BASIC_LIVELIHOOD_RECIPIENT", paths, "수급 중")
    return Check(PASS, "POLICY_NOT_BASIC_LIVELIHOOD", paths, "수급자 아님")


CheckFn = Callable[[PolicyConditions, MolitRules | SeoulRules, Context], Check]

CHECKS: dict[PolicyId, dict[ConditionId, CheckFn]] = {
    PolicyId.MOLIT_YOUTH_MONTHLY_RENT: {
        ConditionId.AGE: _molit_age,
        ConditionId.LIVING_INDEPENDENTLY: _living_independently,
        ConditionId.TENURE: _tenure,
        ConditionId.PUBLIC_RENTAL: _public_rental,
        ConditionId.LANDLORD_RELATION: _molit_landlord,
        ConditionId.CONTRACT_HOLDER: _molit_contract_holder,
        ConditionId.HOME_OWNERSHIP: _molit_home,
        ConditionId.INCOME: _molit_income,
        ConditionId.ASSET: _molit_asset,
        ConditionId.ORIGIN_HOUSEHOLD: _molit_origin_household,
        ConditionId.DUPLICATE_BENEFIT: _duplicate_benefit,
    },
    PolicyId.SEOUL_YOUTH_MONTHLY_RENT: {
        ConditionId.AGE: _seoul_age,
        ConditionId.RESIDENCE_REGION: _seoul_region,
        ConditionId.LIVING_INDEPENDENTLY: _living_independently,
        ConditionId.HOUSEHOLD_TYPE: _seoul_household_type,
        ConditionId.TENURE: _tenure,
        ConditionId.PUBLIC_RENTAL: _public_rental,
        ConditionId.RENT_LIMIT: _seoul_rent_limit,
        ConditionId.LANDLORD_RELATION: _seoul_landlord,
        ConditionId.CONTRACT_HOLDER: _seoul_contract_holder,
        ConditionId.HOME_OWNERSHIP: _seoul_home,
        ConditionId.INCOME: _seoul_income,
        ConditionId.ASSET: _seoul_asset,
        ConditionId.CAR_VALUE: _seoul_car,
        ConditionId.BASIC_LIVELIHOOD: _seoul_basic_livelihood,
        ConditionId.DUPLICATE_BENEFIT: _duplicate_benefit,
    },
}


# ---------------------------------------------------------------------------
# 지원액·주거비 비교 (설계서 4.8절)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BenefitCalc:
    benefit: BenefitEstimate | None
    comparison: HousingCostComparison | None
    missing: tuple[tuple[str, str], ...]  # (path, reason_code)
    used_lease_share: bool


def calculate_benefit(
    policy_id: PolicyId, rules: MolitRules | SeoulRules, c: PolicyConditions, ctx: Context
) -> BenefitCalc:
    """ELIGIBLE 정책의 예상 월 지원액과 지원 전후 주거비."""
    rent_raw = c.lease.monthly_rent_krw
    if rent_raw is None:  # 국토부는 월세 조건이 없어 ELIGIBLE이어도 월세를 모를 수 있다
        return BenefitCalc(None, None, ((Path.MONTHLY_RENT, RC_BENEFIT_RENT_UNKNOWN),), False)
    rent = ctx.share(rent_raw)

    if policy_id is PolicyId.MOLIT_YOUTH_MONTHLY_RENT:
        deduction = c.benefit.housing_benefit_rent_krw
        if deduction is None and c.benefit.basic_livelihood_recipient is True:
            missing = ((Path.HOUSING_BENEFIT_RENT, RC_HOUSING_BENEFIT_DEDUCTION_UNKNOWN),)
            return BenefitCalc(None, None, missing, True)
    else:
        deduction = c.benefit.seoul_housing_voucher_krw
    deduction = deduction or 0  # 차감액을 모르면 0 (설계서 4.8절)

    rule = rules.benefit
    monthly = max(0, min(rent, rule.monthly_max_krw) - deduction)
    benefit = BenefitEstimate(
        monthly_amount_krw=monthly,
        max_months=rule.max_months,
        total_max_krw=monthly * rule.max_months,
        deduction_krw=deduction,
        calculation_code=rule.calculation_code,
    )

    fee_raw = c.lease.maintenance_fee_krw
    if fee_raw is None:  # 관리비를 모르면 비교하지 않는다(명세 6.3절)
        return BenefitCalc(
            benefit, None, ((Path.MAINTENANCE_FEE, RC_MAINTENANCE_FEE_UNKNOWN),), True
        )
    fee = ctx.share(fee_raw)
    comparison = HousingCostComparison(
        policy_id=policy_id,
        before_monthly_krw=rent + fee,
        after_monthly_krw=max(0, rent - monthly) + fee,
        monthly_support_krw=monthly,
        support_months=rule.max_months,
        calculation_code=COST_COMPARE_CODE,
    )
    return BenefitCalc(benefit, comparison, (), True)


# ---------------------------------------------------------------------------
# 조립
# ---------------------------------------------------------------------------


@dataclass
class _PolicyRun:
    eligibility: PolicyEligibility
    notice_codes: list[str]
    missing: list[tuple[str, str]]
    comparison: HousingCostComparison | None
    used_lease_share: bool


def aggregate_status(results: Iterable[ConditionOutcome]) -> EligibilityStatus:
    """FAIL이 하나라도 있으면 INELIGIBLE, FAIL 없이 UNKNOWN이 있으면 NEED_MORE_INFO (설계서 3절)."""
    results = list(results)
    if FAIL in results:
        return EligibilityStatus.INELIGIBLE
    if UNKNOWN in results:
        return EligibilityStatus.NEED_MORE_INFO
    return EligibilityStatus.ELIGIBLE


def _source_ref(rule_set: PolicyRuleSet, source_id: str, **location) -> SourceRef:
    doc = rule_set.sources[source_id]
    return SourceRef(
        source_id=source_id,
        title=doc.title,
        url=doc.url,
        as_of_date=doc.as_of_date,
        **location,
    )


def _run_policy(policy_id: PolicyId, c: PolicyConditions, ctx: Context) -> _PolicyRun:
    rule_set = ctx.rule_set
    rules = rule_set.policy(policy_id)
    checks = CHECKS[policy_id]

    conditions: list[ConditionResult] = []
    notice_codes: list[str] = []
    missing: list[tuple[str, str]] = []
    used_share = False
    for condition_id, rule in rules.conditions.items():  # 규칙 파일(설계서 표) 순서
        check = checks[condition_id](c, rules, ctx)
        conditions.append(
            ConditionResult(
                condition_id=condition_id,
                result=check.result,
                reason_code=check.reason_code,
                required_paths=list(check.required_paths),
                criterion_text=rule.criterion_text,
                safe_actual=check.safe_actual,
                source=_source_ref(
                    rule_set,
                    rule.source.source_id,
                    page=rule.source.page,
                    article=rule.source.article,
                ),
            )
        )
        notice_codes += check.notices
        missing += [(path, check.reason_code) for path in check.missing]
        used_share |= check.used_lease_share

    status = aggregate_status(cond.result for cond in conditions)
    benefit = comparison = None
    if status is EligibilityStatus.ELIGIBLE:
        calc = calculate_benefit(policy_id, rules, c, ctx)
        benefit, comparison = calc.benefit, calc.comparison
        missing += calc.missing
        used_share |= calc.used_lease_share
        if policy_id is PolicyId.SEOUL_YOUTH_MONTHLY_RENT:
            notice_codes.append("SEOUL_LOTTERY")

    eligibility = PolicyEligibility(
        policy_id=policy_id,
        policy_name=rules.name,
        eligibility_status=status,
        conditions=conditions,
        benefit=benefit,
        notices=[],  # judge_eligibility에서 정책 간 안내까지 모아 채운다
        apply=ApplyInfo(**rules.apply.model_dump()),
        rule_version=rule_set.rule_version,
    )
    return _PolicyRun(eligibility, notice_codes, missing, comparison, used_share)


def _unsupported(policy_id: PolicyId, rule_version: str) -> PolicyEligibility:
    return PolicyEligibility(
        policy_id=policy_id,
        policy_name=UNSUPPORTED_POLICY_NAMES[policy_id],
        eligibility_status=EligibilityStatus.NOT_SUPPORTED,
        conditions=[],
        benefit=None,
        notices=[],
        apply=None,
        rule_version=rule_version,
    )


def _notices(rule_set: PolicyRuleSet, codes: Iterable[str]) -> list[PolicyNotice]:
    seen: list[str] = []
    for code in codes:
        if code not in seen:
            seen.append(code)
    return [
        PolicyNotice(
            code=code,
            severity=rule_set.notices[code].severity,
            safe_message=rule_set.notices[code].message,
        )
        for code in seen
    ]


def _unique(items: Iterable) -> list:
    out: list = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def judge_eligibility(
    conditions: PolicyConditions,
    *,
    evaluation_date: date,
    policy_ids: Sequence[PolicyId] | None = None,
    rule_set: PolicyRuleSet | None = None,
) -> PolicyJudgeOutcome:
    """정책 자격을 판정한다.

    Args:
        conditions: 사용자 조건. 빈 값은 "모름"으로 본다.
        evaluation_date: 기준일(execution_context). 국토부 만 30세 여부에만 쓴다(명세 5절).
        policy_ids: 판정할 정책. None이면 지원 정책 전체. 중복은 한 번만 판정한다.
        rule_set: 규칙 묶음. None이면 최신 규칙 버전.
    """
    rule_set = rule_set or load_rule_set()
    requested = _unique(policy_ids) if policy_ids else list(SUPPORTED_POLICIES)
    lease = conditions.lease
    ctx = Context(
        rule_set=rule_set,
        evaluation_date=evaluation_date,
        co_tenants=lease.co_tenant_count or 1,
        assumed_single_tenant=lease.co_tenant_count is None,
    )

    runs: dict[PolicyId, _PolicyRun] = {
        pid: _run_policy(pid, conditions, ctx) for pid in requested if pid in SUPPORTED_POLICIES
    }

    # 정책 간 안내: 두 정책 모두 ELIGIBLE 또는 NEED_MORE_INFO면 동시 수혜 불가(설계서 6절)
    both_open = len(runs) == len(SUPPORTED_POLICIES) and all(
        run.eligibility.eligibility_status
        in (EligibilityStatus.ELIGIBLE, EligibilityStatus.NEED_MORE_INFO)
        for run in runs.values()
    )
    policies: list[PolicyEligibility] = []
    for pid in requested:
        run = runs.get(pid)
        if run is None:
            policies.append(_unsupported(pid, rule_set.rule_version))
            continue
        codes = list(run.notice_codes)
        if both_open:
            codes.append("NO_CONCURRENT_MOLIT_SEOUL")
        if run.used_lease_share and ctx.assumed_single_tenant:
            codes.append("ASSUMED_SINGLE_TENANT")
        if lease.co_tenant_count is not None and lease.co_tenant_count >= 2:
            codes.append("SELF_CHECK_CO_TENANT_ONE_APPLICANT")
        codes += ALWAYS_NOTICES[pid]
        policies.append(run.eligibility.model_copy(update={"notices": _notices(rule_set, codes)}))

    # 부족 정보: (path, reason_code)로 합치고 required_by에 정책을 모은다(명세 6절)
    merged: dict[tuple[str, str], list[str]] = {}
    for pid, run in runs.items():
        for key in run.missing:
            owners = merged.setdefault(key, [])
            if pid.value not in owners:
                owners.append(pid.value)
    missing_fields = [
        MissingField(path=path, reason_code=reason, required_by=owners)
        for (path, reason), owners in merged.items()
    ]

    assumptions = []
    if ctx.assumed_single_tenant and any(run.used_lease_share for run in runs.values()):
        assumptions.append(
            Assumption(path=Path.CO_TENANT_COUNT, value=1, reason_code=ASSUMED_SINGLE_TENANT)
        )

    comparisons = [run.comparison for run in runs.values() if run.comparison is not None]
    calculation_codes = [p.benefit.calculation_code for p in policies if p.benefit is not None] + (
        [COST_COMPARE_CODE] if comparisons else []
    )
    source_ids = _unique(
        cond.source.source_id for p in policies for cond in p.conditions if cond.source.source_id
    )

    any_need_more = any(p.eligibility_status is EligibilityStatus.NEED_MORE_INFO for p in policies)
    return PolicyJudgeOutcome(
        status="NEED_MORE_INFO" if any_need_more else "OK",
        data=PolicyJudgeData(policies=policies, cost_comparisons=comparisons),
        missing_fields=missing_fields,
        assumptions=assumptions,
        evaluation_date=evaluation_date,
        sources=[_source_ref(rule_set, sid) for sid in source_ids],
        calculation_codes=calculation_codes,
        rule_version=rule_set.rule_version,
    )
