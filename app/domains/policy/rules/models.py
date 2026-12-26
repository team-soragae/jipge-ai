"""정책 규칙 YAML의 Pydantic 모델. (ai #50, 담당: 용현)

YAML을 읽을 때 형식과 값의 앞뒤를 검증한다. 검증 항목
- 모르는 필드 금지(오타로 기준값이 빠지는 일 방지)
- 조건별 근거(source_id)가 sources에 있는지
- 정책마다 설계서 3절의 조건이 빠짐없이 있는지
- 중위소득 표: 가구원 수 1부터 연속, 가구원 수·비율이 커질수록 금액이 커지는지
- 안내 문구 코드가 설계서 6절과 같은지
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from app.domains.policy.schemas import (
    ApplicationStatus,
    BenefitProgram,
    ConditionId,
    NoticeSeverity,
    PolicyId,
)

# 설계서 3.1·3.2절 정책별 조건
MOLIT_CONDITIONS = frozenset(
    {
        ConditionId.AGE,
        ConditionId.LIVING_INDEPENDENTLY,
        ConditionId.TENURE,
        ConditionId.PUBLIC_RENTAL,
        ConditionId.LANDLORD_RELATION,
        ConditionId.CONTRACT_HOLDER,
        ConditionId.HOME_OWNERSHIP,
        ConditionId.INCOME,
        ConditionId.ASSET,
        ConditionId.ORIGIN_HOUSEHOLD,
        ConditionId.DUPLICATE_BENEFIT,
    }
)
SEOUL_CONDITIONS = frozenset(
    {
        ConditionId.AGE,
        ConditionId.RESIDENCE_REGION,
        ConditionId.LIVING_INDEPENDENTLY,
        ConditionId.HOUSEHOLD_TYPE,
        ConditionId.TENURE,
        ConditionId.PUBLIC_RENTAL,
        ConditionId.RENT_LIMIT,
        ConditionId.LANDLORD_RELATION,
        ConditionId.CONTRACT_HOLDER,
        ConditionId.HOME_OWNERSHIP,
        ConditionId.INCOME,
        ConditionId.ASSET,
        ConditionId.CAR_VALUE,
        ConditionId.BASIC_LIVELIHOOD,
        ConditionId.DUPLICATE_BENEFIT,
    }
)

# 설계서 6절 안내 문구 코드
NOTICE_CODES = frozenset(
    {
        "RULE_YEAR_2026",
        "SEOUL_LOTTERY",
        "NO_CONCURRENT_MOLIT_SEOUL",
        "ORIGIN_EXEMPTION_LOCAL_APPROVAL",
        "MOLIT_INCOME_ESTIMATE",
        "SEOUL_INCOME_BELOW_MIN_SEE_MOLIT",
        "CONTRACT_HOLDER_RELATIVE_PROOF",
        "MILITARY_CERTIFICATE",
        "SINGLE_PARENT_CERTIFICATE",
        "ASSUMED_SINGLE_TENANT",
        "SELF_CHECK_RESIDENT_REGISTRATION",
        "SELF_CHECK_SUBLEASE_SHARED_ROOM",
        "SELF_CHECK_FOREIGNER",
        "SELF_CHECK_CO_TENANT_ONE_APPLICANT",
    }
)

Krw = Field(ge=0)  # 원 단위 금액
Pct = Field(gt=0, le=1000)  # 기준 중위소득 비율(%)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceDoc(_Strict):
    """근거 문서 (설계서 2절)."""

    title: str
    publisher: str
    url: HttpUrl
    as_of_date: date | None


class SourcePointer(_Strict):
    """근거 위치. 인쇄 쪽 번호(page) 또는 FAQ 문항(article) 중 하나는 있어야 한다."""

    source_id: str
    page: int | None = Field(default=None, ge=1)
    article: str | None = None

    @model_validator(mode="after")
    def _has_location(self) -> Self:
        if self.page is None and self.article is None:
            raise ValueError(f"{self.source_id}: page 또는 article이 필요합니다")
        return self


class ConditionRule(_Strict):
    criterion_text: str = Field(min_length=1)  # 카드에 보여 줄 기준 문구
    source: SourcePointer


class ApplyRule(_Strict):
    apply_url: HttpUrl
    application_status: ApplicationStatus
    period_text: str


class BirthYearRange(_Strict):
    min: int
    max: int

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.min > self.max:
            raise ValueError("birth_year.min이 max보다 큽니다")
        return self


class BenefitRule(_Strict):
    monthly_max_krw: int = Krw
    max_months: int = Field(ge=1)
    calculation_code: str


class OriginHouseholdRule(_Strict):
    exempt_age: int = Field(ge=1)
    local_approval_min_pct: int = Pct
    income_max_pct: int = Pct
    asset_max_krw: int = Krw


class MilitaryExtension(_Strict):
    min_months: int = Field(ge=1)
    birth_year_min: int


class RentLimitRule(_Strict):
    deposit_max_krw: int = Krw
    rent_max_krw: int = Krw
    conversion_rate: Decimal = Field(gt=0, lt=1)
    converted_max_krw: int = Krw
    truncate_unit_krw: int = Field(ge=1)


class _PolicyBase(_Strict):
    name: str
    apply: ApplyRule
    birth_year: BirthYearRange
    asset_max_krw: int = Krw
    benefit: BenefitRule
    duplicate_current_programs: list[BenefitProgram]
    duplicate_past_programs: list[BenefitProgram]
    conditions: dict[ConditionId, ConditionRule]

    required_conditions: ClassVar[frozenset[ConditionId]] = frozenset()  # 하위 클래스가 정한다

    @model_validator(mode="after")
    def _all_conditions(self) -> Self:
        required = self.required_conditions
        given = set(self.conditions)
        if given != required:
            raise ValueError(
                f"{self.name}: 조건 목록이 설계서와 다름 "
                f"(빠짐 {sorted(required - given)}, 남음 {sorted(given - required)})"
            )
        return self


class MolitRules(_PolicyBase):
    """국토부 청년월세 (설계서 3.1·4절)."""

    required_conditions: ClassVar[frozenset[ConditionId]] = MOLIT_CONDITIONS
    income_deduction_rate: Decimal = Field(ge=0, lt=1)
    income_max_pct: int = Pct
    origin_household: OriginHouseholdRule


class SeoulRules(_PolicyBase):
    """서울시 청년월세 (설계서 3.2·4절)."""

    required_conditions: ClassVar[frozenset[ConditionId]] = SEOUL_CONDITIONS
    military_extension: list[MilitaryExtension]
    sido_code_prefix: str = Field(pattern=r"^\d{2}$")
    rent_limit: RentLimitRule
    income_min_pct: int = Pct
    income_max_pct: int = Pct
    car_value_max_krw: int = Krw

    @model_validator(mode="after")
    def _seoul_values(self) -> Self:
        if self.income_min_pct >= self.income_max_pct:
            raise ValueError("서울 소득 하한이 상한보다 크거나 같습니다")
        months = [m.min_months for m in self.military_extension]
        if months != sorted(months, reverse=True):
            raise ValueError("military_extension은 min_months 큰 것부터 적습니다")
        if any(m.birth_year_min >= self.birth_year.min for m in self.military_extension):
            raise ValueError("제대군인 연장 하한은 기본 출생연도 하한보다 앞이어야 합니다")
        return self


class PoliciesRules(_Strict):
    MOLIT_YOUTH_MONTHLY_RENT: MolitRules
    SEOUL_YOUTH_MONTHLY_RENT: SeoulRules


class MedianIncomeTable(_Strict):
    """기준 중위소득 (원/월). table[비율%][가구원 수]."""

    extra_per_person_100: int = Krw
    table: dict[int, dict[int, int]]
    sources: list[SourcePointer] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if 100 not in self.table:
            raise ValueError("중위소득 100% 표가 필요합니다")
        for pct, row in self.table.items():
            sizes = sorted(row)
            if sizes != list(range(1, len(sizes) + 1)):
                raise ValueError(f"중위소득 {pct}%: 가구원 수가 1부터 연속이어야 합니다")
            amounts = [row[s] for s in sizes]
            if amounts != sorted(amounts) or len(set(amounts)) != len(amounts):
                raise ValueError(f"중위소득 {pct}%: 가구원 수가 늘면 금액도 커져야 합니다")
        for size in self.table[100]:
            published = [(pct, row[size]) for pct, row in sorted(self.table.items()) if size in row]
            amounts = [amount for _, amount in published]
            if amounts != sorted(amounts):
                raise ValueError(f"중위소득 {size}인: 비율이 커지면 금액도 커져야 합니다")
        return self

    def base_100(self, household_size: int) -> int:
        """중위소득 100%. 표에 없는 큰 가구는 마지막 값에 1인당 금액을 더한다."""
        if household_size < 1:
            raise ValueError("가구원 수는 1 이상이어야 합니다")
        row = self.table[100]
        last = max(row)
        if household_size <= last:
            return row[household_size]
        return row[last] + self.extra_per_person_100 * (household_size - last)

    def amount(self, pct: int, household_size: int) -> int:
        """중위소득 pct%. 원문 표에 있으면 그 값, 없으면 100% × 비율을 원 단위 반올림."""
        published = self.table.get(pct, {}).get(household_size)
        if published is not None:
            return published
        value = Decimal(self.base_100(household_size)) * Decimal(pct) / Decimal(100)
        return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


class NoticeRule(_Strict):
    severity: NoticeSeverity
    message: str = Field(min_length=1)


class PolicyRuleSet(_Strict):
    """규칙 파일 하나 = 규칙 버전 하나."""

    rule_version: str = Field(pattern=r"^policy-rules-\d{4}\.\d+$")
    base_year: int
    median_income_year: int
    effective_from: date
    sources: dict[str, SourceDoc]
    median_income: MedianIncomeTable
    policies: PoliciesRules
    notices: dict[str, NoticeRule]

    @model_validator(mode="after")
    def _cross_check(self) -> Self:
        if not self.rule_version.startswith(f"policy-rules-{self.base_year}."):
            raise ValueError("rule_version의 연도와 base_year가 다름")

        pointers = list(self.median_income.sources)
        for policy in (
            self.policies.MOLIT_YOUTH_MONTHLY_RENT,
            self.policies.SEOUL_YOUTH_MONTHLY_RENT,
        ):
            pointers += [c.source for c in policy.conditions.values()]
        unknown = sorted({p.source_id for p in pointers} - set(self.sources))
        if unknown:
            raise ValueError(f"sources에 없는 근거 ID: {unknown}")

        if set(self.notices) != NOTICE_CODES:
            given = set(self.notices)
            raise ValueError(
                f"안내 문구 코드가 설계서와 다름 "
                f"(빠짐 {sorted(NOTICE_CODES - given)}, 남음 {sorted(given - NOTICE_CODES)})"
            )
        return self

    def policy(self, policy_id: PolicyId) -> MolitRules | SeoulRules:
        """정책 규칙. 규칙이 없는 정책이면 LookupError (명세 10절 POLICY_RULE_NOT_FOUND)."""
        rules = getattr(self.policies, policy_id.value, None)
        if rules is None:
            raise LookupError(f"정책 규칙이 없습니다: {policy_id}")
        return rules

    def median_income_krw(self, pct: int, household_size: int) -> int:
        """기준 중위소득 pct% 금액(원/월)."""
        return self.median_income.amount(pct, household_size)
