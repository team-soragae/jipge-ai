"""주거지원 정책 검색 · 자격 판정 입출력 스키마. (담당: 용현)

enum·필드 이름은 docs/tools/policy_judge_eligibility.md v0.2 3·4·6절과 같다.
입력 필드는 모두 nullable이고 `None`은 "모름"이다(공통 계약 3절).
모르는 값을 0, False, []로 바꾸지 않는다.
"""

from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

# ---------------------------------------------------------------------------
# enum
# ---------------------------------------------------------------------------


class PolicyId(StrEnum):
    """판정 대상 정책 (명세 3절)."""

    MOLIT_YOUTH_MONTHLY_RENT = "MOLIT_YOUTH_MONTHLY_RENT"  # 국토부 청년월세 지원
    SEOUL_YOUTH_MONTHLY_RENT = "SEOUL_YOUTH_MONTHLY_RENT"  # 서울시 청년월세 지원
    SH_YOUTH_PURCHASE_RENTAL = "SH_YOUTH_PURCHASE_RENTAL"  # SH 청년 매입임대 (미지원)
    YOUTH_SAFE_HOUSING = "YOUTH_SAFE_HOUSING"  # 청년안심주택 (미지원)


class ConditionId(StrEnum):
    """판정 조건 (명세 6.2절)."""

    AGE = "AGE"
    RESIDENCE_REGION = "RESIDENCE_REGION"
    LIVING_INDEPENDENTLY = "LIVING_INDEPENDENTLY"
    HOUSEHOLD_TYPE = "HOUSEHOLD_TYPE"
    TENURE = "TENURE"
    PUBLIC_RENTAL = "PUBLIC_RENTAL"
    RENT_LIMIT = "RENT_LIMIT"
    LANDLORD_RELATION = "LANDLORD_RELATION"
    CONTRACT_HOLDER = "CONTRACT_HOLDER"
    HOME_OWNERSHIP = "HOME_OWNERSHIP"
    INCOME = "INCOME"
    ASSET = "ASSET"
    CAR_VALUE = "CAR_VALUE"
    ORIGIN_HOUSEHOLD = "ORIGIN_HOUSEHOLD"
    BASIC_LIVELIHOOD = "BASIC_LIVELIHOOD"
    DUPLICATE_BENEFIT = "DUPLICATE_BENEFIT"


class BenefitProgram(StrEnum):
    """수혜 이력에 쓰는 사업 (명세 4.4절)."""

    MOLIT_YOUTH_MONTHLY_RENT = "MOLIT_YOUTH_MONTHLY_RENT"
    MOLIT_YOUTH_MONTHLY_RENT_SPECIAL_24 = "MOLIT_YOUTH_MONTHLY_RENT_SPECIAL_24"
    SEOUL_YOUTH_MONTHLY_RENT = "SEOUL_YOUTH_MONTHLY_RENT"
    DISTRICT_YOUTH_MONTHLY_RENT = "DISTRICT_YOUTH_MONTHLY_RENT"
    SEOUL_YOUTH_ALLOWANCE = "SEOUL_YOUTH_ALLOWANCE"
    SELF_RELIANCE_YOUTH_RENT = "SELF_RELIANCE_YOUTH_RENT"


class ApplicationStatus(StrEnum):
    """신청 상태 (명세 6.2절 ApplyInfo)."""

    UPCOMING = "UPCOMING"
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    ALWAYS_OPEN = "ALWAYS_OPEN"


class NoticeSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"


class MaritalStatus(StrEnum):
    """혼인 상태 (명세 4.1절)."""

    NEVER_MARRIED = "NEVER_MARRIED"
    MARRIED = "MARRIED"
    PREVIOUSLY_MARRIED = "PREVIOUSLY_MARRIED"


class TenureType(StrEnum):
    """임차 형태 (명세 4.3절). 반전세·무보증 월세는 MONTHLY_RENT."""

    MONTHLY_RENT = "MONTHLY_RENT"
    JEONSE = "JEONSE"


class LandlordRelation(StrEnum):
    """임대인과의 관계 (명세 4.3절)."""

    NONE = "NONE"
    PARENT = "PARENT"
    SPOUSE = "SPOUSE"
    OTHER_WITHIN_2ND_DEGREE = "OTHER_WITHIN_2ND_DEGREE"


class ContractHolder(StrEnum):
    """계약서상 임차인 (명세 4.3절)."""

    SELF = "SELF"
    RELATIVE_WITHIN_2ND_DEGREE = "RELATIVE_WITHIN_2ND_DEGREE"
    OTHER = "OTHER"


class ConditionOutcome(StrEnum):
    """조건별 판정 (명세 6.2절 ConditionResult.result)."""

    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class EligibilityStatus(StrEnum):
    """정책별 상태 (명세 5절 3번)."""

    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    NEED_MORE_INFO = "NEED_MORE_INFO"
    NOT_SUPPORTED = "NOT_SUPPORTED"


# ---------------------------------------------------------------------------
# 입력 (명세 4절)
# ---------------------------------------------------------------------------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PersonInput(_Input):
    birth_date: date | None = None
    lives_with_parents: bool | None = None
    marital_status: MaritalStatus | None = None
    has_children: bool | None = None
    spouse_birth_date: date | None = None
    military_service_months: int | None = Field(default=None, ge=0)  # 0은 해당 없음


class HouseholdInput(_Input):
    size: int | None = Field(default=None, ge=1)  # 청년가구 가구원 수(부모 제외)


class IncomeInput(_Input):
    household_monthly_krw: int | None = Field(default=None, ge=0)  # 국토부: 청년가구 세전 월소득
    health_insurance_dependent: bool | None = None  # 서울
    insured_household_size: int | None = Field(default=None, ge=1)  # 서울
    insured_household_monthly_krw: int | None = Field(default=None, ge=0)  # 서울


class OriginHouseholdInput(_Input):
    size: int | None = Field(default=None, ge=1)
    monthly_income_krw: int | None = Field(default=None, ge=0)
    total_assets_krw: int | None = Field(default=None, ge=0)  # 부채 차감 후


class AssetInput(_Input):
    general_krw: int | None = Field(default=None, ge=0)  # 자동차 제외, 부채 미차감
    car_value_krw: int | None = Field(default=None, ge=0)
    deposit_loan_krw: int | None = Field(default=None, ge=0)  # 국토부 차감용
    owns_home: bool | None = None  # 오피스텔 제외
    owns_residential_officetel: bool | None = None  # 서울


class LeaseInput(_Input):
    sigungu_code: str | None = Field(default=None, pattern=r"^\d{5}$")
    tenure_type: TenureType | None = None
    is_public_rental: bool | None = None
    deposit_krw: int | None = Field(default=None, ge=0)
    monthly_rent_krw: int | None = Field(default=None, ge=0)  # 관리비 제외
    maintenance_fee_krw: int | None = Field(default=None, ge=0)
    co_tenant_count: int | None = Field(default=None, ge=1)
    landlord_relation: LandlordRelation | None = None
    contract_holder: ContractHolder | None = None


class BenefitInput(_Input):
    basic_livelihood_recipient: bool | None = None
    housing_benefit_rent_krw: int | None = Field(default=None, ge=0)  # 국토부 차감
    seoul_housing_voucher_krw: int | None = Field(default=None, ge=0)  # 서울 차감
    current_programs: list[BenefitProgram] | None = None  # []은 "받는 사업 없음"
    past_programs: list[BenefitProgram] | None = None


class PolicyConditions(_Input):
    """판정에 쓰는 사용자 조건 묶음. state `conditions.*`를 Tool Adapter가 옮겨 담는다."""

    person: PersonInput = PersonInput()
    household: HouseholdInput = HouseholdInput()
    income: IncomeInput = IncomeInput()
    origin_household: OriginHouseholdInput = OriginHouseholdInput()
    asset: AssetInput = AssetInput()
    lease: LeaseInput = LeaseInput()
    benefit: BenefitInput = BenefitInput()


# ---------------------------------------------------------------------------
# 공통 모델 (공통 계약 6.1절과 필드를 똑같이 맞춘 임시 모델)
# TODO(#51): 소민이 app/schemas/에 공통 모델을 만들면 그쪽 import로 바꾸고 아래 세 개는 지운다.
# ---------------------------------------------------------------------------


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceRef(_Out):
    source_id: str | None = None
    title: str
    url: HttpUrl | None = None
    as_of_date: date | None = None
    page: int | None = Field(default=None, ge=1)
    article: str | None = None
    chunk_id: str | None = None


class MissingField(_Out):
    path: str
    reason_code: str
    required_by: list[str] = []


class Assumption(_Out):
    path: str
    value: Any
    reason_code: str


# ---------------------------------------------------------------------------
# 출력 (명세 6절)
# ---------------------------------------------------------------------------


class ConditionResult(_Out):
    condition_id: ConditionId
    result: ConditionOutcome
    reason_code: str
    required_paths: list[str]
    criterion_text: str
    safe_actual: str | None  # 비민감 표시값만. 소득·재산은 원값 대신 "기준 이하" 등
    source: SourceRef


class BenefitEstimate(_Out):
    monthly_amount_krw: int
    max_months: int
    total_max_krw: int
    deduction_krw: int
    calculation_code: str


class PolicyNotice(_Out):
    code: str
    severity: NoticeSeverity
    safe_message: str


class ApplyInfo(_Out):
    apply_url: HttpUrl
    application_status: ApplicationStatus
    period_text: str


class WhatIfChangeKind(StrEnum):
    """What-if에서 달라진 항목 종류 (ai #55)."""

    ELIGIBILITY_STATUS = "ELIGIBILITY_STATUS"  # 정책 판정 상태
    CONDITION_RESULT = "CONDITION_RESULT"  # 조건별 PASS/FAIL/UNKNOWN
    MONTHLY_BENEFIT = "MONTHLY_BENEFIT"  # 예상 월 지원액(원). 지원 대상이 아니면 null


class WhatIfChange(_Out):
    """원래 조건 결과(before)와 가정 조건 결과(after)의 차이 하나. 입력 원값은 담지 않는다."""

    kind: WhatIfChangeKind
    condition_id: ConditionId | None = None  # CONDITION_RESULT일 때만
    before: str | int | None
    after: str | int | None


class PolicyEligibility(_Out):
    policy_id: PolicyId
    policy_name: str
    eligibility_status: EligibilityStatus
    conditions: list[ConditionResult]
    benefit: BenefitEstimate | None
    notices: list[PolicyNotice]
    apply: ApplyInfo | None  # NOT_SUPPORTED 정책은 규칙이 없어 None
    rule_version: str
    what_if_changes: list[WhatIfChange] | None = None  # What-if가 아니면 null (ai #55)


class HousingCostComparison(_Out):
    policy_id: PolicyId
    before_monthly_krw: int
    after_monthly_krw: int
    monthly_support_krw: int
    support_months: int
    calculation_code: str
    is_estimate: Literal[True] = True


class PolicyJudgeData(_Out):
    """ToolResult.data (명세 6.1절)."""

    policies: list[PolicyEligibility]
    cost_comparisons: list[HousingCostComparison]


class PolicyJudgeOutcome(_Out):
    """판정 엔진 결과. 공통 ToolResult가 생기면 service가 이 값을 그대로 옮겨 담는다."""

    status: Literal["OK", "NEED_MORE_INFO"]
    data: PolicyJudgeData
    missing_fields: list[MissingField]
    assumptions: list[Assumption]
    evaluation_date: date
    sources: list[SourceRef]
    calculation_codes: list[str]
    rule_version: str


# ---------------------------------------------------------------------------
# Tool 입력·출력 (명세 1·3·6절, 공통 계약 5·6절)
# TODO(#51): 소민이 app/schemas/에 ExecutionContext·ToolWarning·ResultBasis·ToolResult를
# 만들면 그쪽 import로 바꾸고 아래 임시 모델은 지운다. 필드는 공통 계약과 같다.
# ---------------------------------------------------------------------------


class ExecutionContext(_Input):
    """Adapter가 주입하는 실행 컨텍스트 (공통 계약 5절). LLM 인자가 아니다."""

    evaluation_date: date = Field(description="판정 기준일")
    rule_version: str | None = Field(
        default=None, description="정책 규칙 버전. 없으면 최신 버전을 쓴다"
    )
    data_version: str | None = Field(default=None, description="정책 판정은 쓰지 않는다")


class PolicyJudgeRequest(PolicyConditions):
    """`policy_judge_eligibility` 입력 (명세 3·4절)."""

    policy_ids: list[PolicyId] | None = Field(
        default=None, description="판정할 정책. 없으면 지원 정책 전체"
    )
    overrides: dict[str, Any] | None = Field(
        default=None,
        description=(
            "What-if 가정값 (ai #55). state 경로(예: conditions.income.householdMonthlyKrw)를 "
            "키로, 가정한 값을 값으로 준다. 원래 조건과 저장된 state는 바뀌지 않는다"
        ),
    )
    execution_context: ExecutionContext


class ToolWarning(_Out):
    code: str
    severity: NoticeSeverity
    message_key: str
    safe_message: str


class ResultBasis(_Out):
    evaluation_date: date
    sources: list[SourceRef] = []
    calculation_codes: list[str] = []


class PolicyJudgeResult(_Out):
    """`ToolResult[PolicyJudgeData]` (공통 계약 6절, 명세 6절)."""

    status: Literal["OK", "NEED_MORE_INFO"]
    data: PolicyJudgeData
    missing_fields: list[MissingField]
    warnings: list[ToolWarning]
    assumptions: list[Assumption]
    basis: ResultBasis
    rule_version: str
    data_version: str | None


# ---------------------------------------------------------------------------
# policy_search_notices (docs/tools/policy_search_notices.md 4·6절)
# ToolResult는 공통 모델(app/schemas/tool_result.py)을 쓴다.
# ---------------------------------------------------------------------------

QUESTION_MAX_CHARS = 500
DEFAULT_TOP_K = 5
MAX_TOP_K = 10


class NoticeSearchOperation(StrEnum):
    LIST_NOTICES = "LIST_NOTICES"  # 구별 공고 목록 (ai #54)
    SEARCH_PASSAGES = "SEARCH_PASSAGES"  # 공고문 원문 문단 검색 (ai #53)


class PolicySearchRequest(_Input):
    """`policy_search_notices` 입력 (명세 4절)."""

    operation: NoticeSearchOperation = Field(description="공고 목록 조회 또는 공고문 원문 검색")
    district_codes: list[Annotated[str, Field(pattern=r"^\d{5}$")]] = Field(
        default=[], description="시군구 코드 5자리. 비면 서울 전체 (공고 목록용)"
    )
    question: str | None = Field(
        default=None,
        min_length=1,
        max_length=QUESTION_MAX_CHARS,
        description="원문 검색용 완결된 질문. 개인정보(나이·소득 값 등)는 넣지 않는다",
    )
    policy_ids: list[PolicyId] = Field(default=[], description="검색 범위 정책. 비면 전체")
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K, description="검색 개수")
    execution_context: ExecutionContext

    @model_validator(mode="after")
    def _question_for_search(self) -> "PolicySearchRequest":
        if self.operation is NoticeSearchOperation.SEARCH_PASSAGES and not (
            self.question and self.question.strip()
        ):
            raise ValueError("SEARCH_PASSAGES에는 question이 필요하다")
        return self


class NoticePassage(BaseModel):
    """검색된 공고문 문단 (명세 6절). score는 ToolResult에만 두고 Card·LLM에는 넘기지 않는다."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    notice_id: str
    notice_title: str = Field(description="공고명")
    source_title: str = Field(description="문단이 나온 문서명 (공고문·FAQ·매뉴얼)")
    page: int | None = Field(default=None, ge=1)
    clause: str | None = Field(default=None, description="조항·제목")
    content: str
    url: HttpUrl
    score: float = Field(description="코사인 유사도(1 - 거리). 클수록 가깝다")


class Notice(BaseModel):
    """공고 목록 한 건 (명세 6절 Notice, REQ-028·D-29·D-31)."""

    model_config = ConfigDict(extra="forbid")

    notice_id: str
    policy_id: str | None = Field(description="판정 규칙의 정책 ID. 없으면 판정 미지원 공고")
    provider: str = Field(description="공고 기관: MOLIT, SEOUL, SH, LH")
    title: str = Field(description="공고명")
    district: str | None = Field(description="구 이름. null이면 서울 전체 공고")
    sigungu_code: str | None = Field(description="시군구 코드 5자리. null이면 서울 전체 공고")
    notice_date: date = Field(description="공고일")
    apply_start: date | None = Field(description="접수 시작일")
    apply_end: date | None = Field(description="접수 마감일")
    apply_status: ApplicationStatus = Field(description="기준일로 다시 계산한 접수 상태")
    is_previous: bool = Field(
        description="모집 중·30일 안 시작 공고가 없어 대신 보여 주는 최근 공고인지 (D-31)"
    )
    expected_next_month: str | None = Field(
        description="다음 모집 예상 달(YYYY-MM). 최근 공고일 기준이며 최근 공고일 때만 값이 있다"
    )
    url: HttpUrl


class PolicySearchData(BaseModel):
    """ToolResult.data (명세 6절)."""

    model_config = ConfigDict(extra="forbid")

    notices: list[Notice] = []
    passages: list[NoticePassage] = []
