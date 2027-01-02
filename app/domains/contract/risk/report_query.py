"""저장된 위험분석 보고서에서 질문과 관련된 부분만 꺼낸다. (ai #67, 담당: 화영)

Tool 명세: docs/tools/contract_get_report.md. 섹션 구성: OCR·위험분석 설계서 10.1절

    1. 보고서 받기      fetch_report   Spring 내부 API. 본인 보고서인지는 Spring이 확인한다
    2. 필요한 부분 고르기  build_answer   필요한 항목만 남기고, 코드 값에 설명 문장을 붙인다

돌려주는 것 (요약은 어떤 질문이든 항상 함께 준다)
    섹션을 고르면       고른 항목만                    "근저당은 얼마야?"
    섹션을 비우면       문제가 된 항목 전부 + 등기부로 확인할 수 없는 항목   "이 집 왜 위험해?"
    등기부 주소가 계약할 집과 다르면, 무엇을 묻든 "주소가 다름" 항목을 함께 준다
    요약에는 등급별 항목 이름도 적는다. 한 항목만 물어도 다른 위험 신호를 알 수 있다.
    문제없는 항목은 이름만 요약에 적는다. 고르지 않아도 "압류는 없어?"에 답할 수 있다

판정과 수치는 저장된 값을 그대로 쓴다. 다시 계산하지 않는다(NFR-014).
설명 문장도 코드가 만든다. LLM이 코드 값의 뜻을 짐작하지 않게 하기 위해서다(설계서 2.3절).
전체 보고서와 건물번호 이하 주소는 내보내지 않는다(NFR-031, 설계서 11.2절).
"""

import logging
from datetime import date, datetime
from enum import StrEnum
from typing import Any

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.clients.spring import get_spring_settings
from app.core.exceptions import ExternalAPIError, JipgeError, NotFoundError
from app.domains.contract.risk.deposit_ratio import CHECK_NEEDED_FROM, SIGNAL_FROM
from app.domains.contract.risk.masking import mask_address_for_summary
from app.domains.contract.risk.report import LEVEL_LABELS
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    REGISTRY_RULES,
    RULE_VERSION,
)
from app.domains.contract.risk.sale_price import KST
from app.schemas.tool_result import ResultBasis, ToolResult, ToolResultStatus

logger = logging.getLogger(__name__)

TIMEOUT_SEC = 2.0  # 보고서 조회 제한 시간 (Tool 명세 5절)


# ---------------------------------------------------------------------------
# 설명 문구. 코드 값(MORTGAGE 등)을 사람이 읽는 말로 바꾼다
# ---------------------------------------------------------------------------

# 항목 등급의 화면 문구. 전체 등급 3개에 "확인 불가"를 더한다(전체 등급에는 확인 불가가 없다)
FINDING_LEVEL_LABELS = {**LEVEL_LABELS, LEVEL_UNKNOWN: "확인 불가"}
# 판정 항목 11개의 이름 (등기부 8개 + 보증금 비율 + 건물 용도 + 주소 일치)
FINDING_TITLES = {
    "AUCTION": "경매개시결정",
    "SEIZURE": "압류",
    "PROVISIONAL_SEIZURE": "가압류",
    "PROVISIONAL_REGISTRATION": "가등기",
    "LEASE_REGISTRATION": "임차권등기",
    "TRUST": "신탁",
    "MORTGAGE": "근저당",
    "JEONSE_RIGHT": "전세권",
    "DEPOSIT_RATIO": "보증금 비율",
    "BUILDING_USE": "건물 용도",
    "ADDRESS_MATCH": "등기부 주소 일치",
}
# 등기부에서 읽는 항목 8개의 코드 (AUCTION, SEIZURE, MORTGAGE 등)
REGISTRY_CODES = {rule.code for rule in REGISTRY_RULES}
# 등기부 항목 8개가 아닌 것의 판정 이유 (설계서 7.2.1~7.2.3절)
REASON_TEXTS = {
    "CONTRACT_SALE_PRICE_UNAVAILABLE": (
        "매매 시세를 찾지 못해 비율을 계산하지 못했습니다. 주변의 비슷한 집 시세를 직접 확인하세요."
    ),
    "CONTRACT_DEPOSIT_RATIO_UNREADABLE": (
        "근저당 금액을 알 수 없어 비율을 계산하지 못했습니다."
        " 등기부 원본에서 채권최고액을 확인하세요."
    ),
    "CONTRACT_BUILDING_USE_RESIDENTIAL": "건축물대장의 용도가 주거용입니다.",
    "CONTRACT_BUILDING_USE_NON_RESIDENTIAL": "건축물대장의 용도가 주거용이 아닙니다.",
    "CONTRACT_BUILDING_USE_MIXED": "한 호실에 주거용과 주거용이 아닌 용도가 섞여 있습니다.",
    "CONTRACT_BUILDING_USE_UNREADABLE": (
        "건축물대장에서 용도를 확인하지 못했습니다. 건축물대장을 발급받아 직접 확인하세요."
    ),
    "CONTRACT_ADDRESS_MATCH_SAME": "등기부 주소가 계약할 집의 주소와 같습니다.",
    "CONTRACT_ADDRESS_MATCH_DIFFERENT": (
        "등기부 주소가 계약할 집의 주소와 다릅니다. 다른 집의 등기부일 수 있습니다."
    ),
    "CONTRACT_ADDRESS_MATCH_MULTI_LOT": "지번이 다르지만 여러 필지에 걸친 건물입니다.",
    "CONTRACT_ADDRESS_MATCH_UNREADABLE": (
        "등기부 주소를 비교하지 못했습니다. 등기부의 주소가 계약할 집과 같은지 직접 확인하세요."
    ),
}
# 주소가 다르면 등기부 항목 8개의 설명에 붙인다. "압류가 없습니다"도 다른 집의 내용일 수 있다
REGISTRY_DIFFERENT_ADDRESS_TEXT = (
    " 다만 등기부 주소와 입력한 주소가 달라 계약할 집의 내용이 아닐 수 있습니다."
)
# 근저당은 올린 등기부, 시세는 입력한 주소의 값이라 주소가 다르면 서로 다른 집을 비교한 것이 된다
RATIO_DIFFERENT_ADDRESS_TEXT = (
    " 다만 등기부 주소와 입력한 주소가 달라 정확하지 않은 결과입니다."
    " 근저당은 올린 등기부, 시세는 입력한 주소를 기준으로 계산했습니다."
)
# 등기가 있을 때 왜 조심해야 하는지. "왜 위험해?"에 LLM이 지어내지 않고 답하게 한다
# 일반적인 위험만 적는다. 이 집의 순위나 효력은 법률관계에 따라 달라 단정하지 않는다
RISK_TEXTS = {
    "AUCTION": ("이미 경매가 시작된 집이라 보증금을 돌려받지 못하거나 집을 비워야 할 수 있습니다."),
    "SEIZURE": (
        "세금 체납이나 빚 등으로 집을 마음대로 팔 수 없게 묶은 등기입니다."
        " 경매나 공매로 이어질 수 있습니다."
    ),
    "PROVISIONAL_SEIZURE": (
        "집주인에게 받을 돈이 있다고 주장하는 쪽이 집을 임시로 묶어 둔 등기입니다."
        " 경매로 이어질 수 있습니다."
    ),
    "PROVISIONAL_REGISTRATION": (
        "나중에 본등기가 되면 집주인이 바뀌어, 세입자가 권리를 주장하기 어려울 수 있습니다."
    ),
    "LEASE_REGISTRATION": "이전 세입자가 보증금을 돌려받지 못했다는 뜻일 수 있습니다.",
    "TRUST": (
        "집을 빌려줄 권한이 신탁회사에 있을 수 있습니다."
        " 권한이 없는 사람과 계약하면 세입자로 보호받지 못할 수 있습니다."
    ),
    "MORTGAGE": (
        "집이 경매로 넘어가고 근저당의 순위가 보증금보다 앞서면,"
        " 보증금을 다 돌려받지 못할 수 있습니다."
    ),
    "JEONSE_RIGHT": (
        "집이 경매로 넘어가고 전세권의 순위가 보증금보다 앞서면,"
        " 보증금을 다 돌려받지 못할 수 있습니다."
    ),
}
# 권장 확인 조치. 위험 신호나 확인 필요일 때 사용자가 할 일
ACTION_TEXTS = {
    "AVOID_OR_EXPERT_CHECK": "계약을 피하거나 전문가에게 꼭 확인하세요.",
    "CHECK_CANCELLATION_BEFORE_CONTRACT": (
        "계약 전에 말소되는지 확인하세요. 집주인에게 언제 말소하는지 묻고,"
        " 계약 직전과 잔금을 치르는 날 등기부를 다시 발급받아 확인하세요."
    ),
    "CHECK_OWNERSHIP_TRANSFER_RISK": (
        "소유권이 다른 사람에게 넘어갈 수 있는지 확인하세요."
        " 집주인에게 가등기를 한 이유와 말소할 수 있는지 물어보세요."
    ),
    "CHECK_PREVIOUS_DEPOSIT_RETURN": (
        "이전 세입자가 보증금을 돌려받았는지 확인하세요."
        " 집주인에게 돌려준 자료와 말소할 수 있는지 물어보세요."
    ),
    "CHECK_TRUST_CONSENT": (
        "신탁회사(수탁자)의 동의서를 확인하세요. 신탁원부에서 누가 임대할 수 있는지도 확인하세요."
    ),
    "CHECK_MORTGAGE_BALANCE": (
        "채권최고액 기준이라 실제 대출 잔액은 더 적을 수 있습니다. 실제 잔액을 확인하세요."
        " 집주인에게 금융기관의 대출 잔액 증명서를 보여 달라고 요청하세요."
    ),
    "CHECK_SENIOR_JEONSE": (
        "먼저 설정된 전세권의 금액을 확인하세요. 집주인에게 언제 말소하는지도 물어보세요."
    ),
    "CHECK_DEPOSIT_RATIO": (
        "집값에 비해 근저당과 보증금의 합이 큰지 확인하세요."
        " 전세보증금 반환보증에 가입할 수 있는지도 알아보세요."
    ),
    "CHECK_RESIDENTIAL_USE": "주거용으로 쓸 수 있는지(전입신고 등) 확인하세요.",
    "CHECK_REGISTRY_ADDRESS": "계약할 집의 등기부가 맞는지 확인하세요.",
    "CHECK_REGISTRY_LOT": "여러 필지 건물이니 등기부의 지번을 확인하세요.",
}
# 등기부만으로 확인할 수 없는 항목 (REQ-044) + 건축물 참고 안내 (설계서 7.2.4절)
UNCHECKED_TEXTS = {
    "SENIOR_TENANT": (
        "먼저 들어온 세입자(선순위 임차인)와 그 보증금: 집주인에게 확정일자 부여현황을 요청하세요"
    ),
    "TAX_ARREARS": "집주인의 국세·지방세 체납: 집주인에게 납세증명서를 요청하세요",
    "ILLEGAL_BUILDING": "위반건축물 여부: 건축물대장에서 확인하세요",
    "OWNER_IDENTITY": "계약하는 사람이 집주인 본인인지: 신분증과 등기부의 소유자를 비교하세요",
    "OFFICETEL": "오피스텔: 전입신고와 주거용 사용이 가능한지",
    "BASEMENT": "계약할 호실이 지하층입니다",
    "MULTI_TENANT": "다가구·다중주택: 다른 세입자들의 보증금(전입세대 열람, 확정일자 부여 현황)",
}
# 요약 뒤에 이름을 붙이는 등급. 확인 불가는 저장된 요약에 개수가 있고 항목으로도 나간다
SUMMARY_LABELS = {
    LEVEL_SIGNAL: "위험 신호가 있는 항목",
    LEVEL_CHECK_NEEDED: "확인이 필요한 항목",
    LEVEL_NO_SIGNAL: "위험 신호가 없는 항목",
}
# 등기부의 구역. 갑구는 소유권, 을구는 근저당·전세권 같은 소유권 외의 권리
SECTION_LABELS = {"GAPGU": "갑구", "EULGU": "을구"}
# 매매 시세를 구할 때 실거래를 모은 범위
SCOPE_LABELS = {"SAME_BUILDING": "같은 건물", "SAME_DONG": "같은 동", "SAME_GU": "같은 구"}


# ---------------------------------------------------------------------------
# 입력
# ---------------------------------------------------------------------------


class ReportSection(StrEnum):
    """분석 결과에서 꺼낼 수 있는 부분 (설계서 10.1절). 여기 없는 값은 받지 않는다."""

    SUMMARY = "SUMMARY"  # 요약만
    DEPOSIT_RATIO = "DEPOSIT_RATIO"  # 보증금 비율
    UNCHECKED_ITEMS = "UNCHECKED_ITEMS"  # 등기부만으로 확인할 수 없는 항목
    # 아래는 판정 항목 하나씩. "FINDING:" 뒤가 항목 코드다
    AUCTION = "FINDING:AUCTION"
    SEIZURE = "FINDING:SEIZURE"
    PROVISIONAL_SEIZURE = "FINDING:PROVISIONAL_SEIZURE"
    PROVISIONAL_REGISTRATION = "FINDING:PROVISIONAL_REGISTRATION"
    LEASE_REGISTRATION = "FINDING:LEASE_REGISTRATION"
    TRUST = "FINDING:TRUST"
    MORTGAGE = "FINDING:MORTGAGE"
    JEONSE_RIGHT = "FINDING:JEONSE_RIGHT"
    BUILDING_USE = "FINDING:BUILDING_USE"
    ADDRESS_MATCH = "FINDING:ADDRESS_MATCH"


class _Input(BaseModel):
    """입력 모델의 공통 설정. 정해지지 않은 필드가 들어오면 오류를 낸다."""

    model_config = ConfigDict(extra="forbid")


class AuthContext(_Input):
    """로그인한 회원. 서버(Agent 실행 코드)가 로그인 정보에서 꺼내 넣는다. LLM이 정하지 않는다."""

    member_id: int = Field(ge=1, description="회원 ID")


class ExecutionContext(_Input):
    """Tool 실행 기준값. 서버(Agent 실행 코드)가 넣는다. LLM이 정하지 않음(공통 계약 5절)."""

    evaluation_date: date = Field(description="조회 기준일")
    rule_version: str | None = Field(default=None, description="저장된 보고서 조회라 쓰지 않는다")
    data_version: str | None = Field(default=None, description="저장된 보고서 조회라 쓰지 않는다")


class ReportQueryRequest(_Input):
    """Tool이 받는 입력. 어떤 보고서에서 / 무엇을 / 누가 / 언제 묻는지."""

    # 어떤 보고서인지. "res_" 뒤에 영문 대문자·숫자 26자(ULID)
    source_result_id: str = Field(
        pattern=r"^res_[0-9A-Z]{26}$", description="위험분석 결과 ID (analysis_results.id)"
    )
    # 무엇을 물었는지. 예: ["FINDING:MORTGAGE"]. 비우면 문제가 된 항목 전부
    requested_sections: list[ReportSection] = Field(
        default_factory=list,
        max_length=len(ReportSection),
        description=(
            "질문과 관련된 부분만 고른다. 전체를 묻거나 맞는 것이 없으면 비운다"
            "(문제가 된 항목과 등기부로 확인할 수 없는 항목을 돌려준다)"
        ),
    )
    auth_context: AuthContext
    execution_context: ExecutionContext


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------


class FindingEvidence(BaseModel):
    """판정 근거가 된 등기 한 건."""

    section: str  # 갑구 / 을구
    rank_no: str | None  # 순위번호
    registered_at: str | None  # 접수일
    holder_masked: str | None  # 분석할 때 이미 가린 이름


class ReportFinding(BaseModel):
    """항목 하나의 결과와 설명."""

    code: str  # 항목 코드 (예: MORTGAGE)
    title: str  # 항목 이름 (예: 근저당)
    level: str  # 등급 코드 (예: CHECK_NEEDED)
    level_label: str  # 등급 문구 (예: 확인 필요)
    reason_code: str  # 판정 이유 코드 (예: CONTRACT_MORTGAGE_EXISTS)
    explanation: str  # 왜 이 결과인지. 보증금 비율이면 계산식
    evidence: list[FindingEvidence]
    action: str | None  # 권장 확인 조치


class ReportData(BaseModel):
    """findings와 unchecked_items는 고른 섹션에 따라 비어 있을 수 있다. 나머지는 항상 있다."""

    source_result_id: str
    address_masked: str | None  # 시군구와 도로명만
    overall_level: str  # 전체 등급 코드
    overall_level_label: str  # 전체 등급 문구 (예: 위험 신호 있음)
    summary: str  # 전체 등급과 개수를 설명하는 문장 + 등급별 항목 이름 + 언제 기준인지
    report_created_at: datetime  # 분석 시각(한국 시간)
    findings: list[ReportFinding]  # 질문에 맞는 항목들
    unchecked_items: list[str]  # 등기부만으로 확인할 수 없는 항목
    notices: list[str]  # 고지 문구. 답변에 함께 보여 준다(NFR-005)


# 모든 Tool이 함께 쓰는 결과 형식(ToolResult)에 보고서 내용을 담은 것
ReportQueryResult = ToolResult[ReportData]


# ---------------------------------------------------------------------------
# Spring에 저장된 보고서 (report.build_report() 결과). 쓰는 값만 읽는다
# 위의 출력 모델과 비슷하지만 이쪽은 "저장된 모양"이다. 코드 값뿐이고 설명 문장이 없다
# 모양이 다르면 여기서 ValidationError가 나서 build_answer가 ReportFormatError로 바꾼다
# ---------------------------------------------------------------------------


class _SavedEvidence(BaseModel):
    section: str
    rank_no: str | None
    registered_at: str | None
    holder_masked: str | None


class _SavedFinding(BaseModel):
    code: str
    level: str
    reason_code: str
    evidence: list[_SavedEvidence]
    values: dict[str, Any] | None  # 설명에 쓰는 숫자 (예: 채권최고액 합계, 매매 시세)
    action_key: str | None  # 권장 조치 코드. ACTION_TEXTS에서 문장을 찾는다


class _SavedNotice(BaseModel):
    text: str


class _SavedData(BaseModel):
    overall_level: str
    summary_text: str
    address: str
    findings: list[_SavedFinding]
    unchecked_items: list[str]
    building_notes: list[str]
    notices: list[_SavedNotice]
    issued_date: date | None = None  # 등기부 발급일
    analyzed_at: AwareDatetime  # 시간대가 없으면 형식 오류. 어느 나라 시각인지 짐작하지 않는다


class _SavedReport(BaseModel):
    data: _SavedData
    rule_version: str | None
    data_version: str | None


# ---------------------------------------------------------------------------
# 오류. message는 사용자에게 보일 수 있어 원인은 로그에만 남긴다
# ---------------------------------------------------------------------------


class ReportNotFoundError(NotFoundError):
    """보고서가 없거나 본인 것이 아님. 둘을 구분해 알리지 않는다."""

    code = "CONTRACT_REPORT_NOT_FOUND"
    message = "보고서를 찾을 수 없어요. 위험분석 이력에서 확인해 주세요."


class ReportUnavailableError(ExternalAPIError):
    """Spring에서 보고서를 받지 못함."""

    message = "지금은 보고서를 불러올 수 없어요. 잠시 후 다시 시도해 주세요."


class ReportFormatError(JipgeError):
    """저장된 보고서의 모양이 다름. 다시 시도해도 같으므로 외부 오류와 나눈다."""

    message = "이 보고서의 내용을 읽을 수 없어요. 다시 분석해 주세요."


# ---------------------------------------------------------------------------
# 1. 보고서 받기
# ---------------------------------------------------------------------------


async def fetch_report(client: httpx.AsyncClient, result_id: str, member_id: int) -> Any:
    """GET /internal/v1/results/{resultId}?memberId= → analysis_results.output.

    로그에는 결과 ID와 상태만 남긴다. 보고서 내용은 남기지 않는다(NFR-017).
    """
    # Spring 주소와 서비스 토큰. 토큰은 "FastAPI가 보낸 요청"임을 Spring에 증명하는 값이다
    settings = get_spring_settings()
    headers = {}
    if settings.worker_token:  # 로컬은 비어 있을 수 있다
        headers["X-Service-Token"] = settings.worker_token.get_secret_value()
    try:
        response = await client.get(
            f"{settings.base_url}/internal/v1/results/{result_id}",
            params={"memberId": member_id},
            headers=headers,
            timeout=TIMEOUT_SEC,
        )
    except httpx.HTTPError as e:  # 연결 실패나 시간 초과. Spring의 대답을 받지 못했다
        logger.error("보고서 조회 실패 resultId=%s error=%s", result_id, type(e).__name__)
        raise ReportUnavailableError from None
    # 여기부터는 대답은 받은 경우. 404는 보고서가 없거나 본인 것이 아닌 것
    if response.status_code == httpx.codes.NOT_FOUND:
        raise ReportNotFoundError
    # 그 밖의 실패 (403 토큰 오류, 500 서버 오류 등)
    if response.status_code != httpx.codes.OK:
        logger.error("보고서 조회 실패 resultId=%s status=%d", result_id, response.status_code)
        raise ReportUnavailableError
    try:
        return response.json()
    except ValueError:
        logger.error("보고서 조회 실패 resultId=%s error=JSON 아님", result_id)
        raise ReportUnavailableError from None


# ---------------------------------------------------------------------------
# 2. 필요한 부분 고르기
# ---------------------------------------------------------------------------


def _deposit_ratio_text(values: dict[str, Any], rule_version: str | None) -> str:
    """보증금 비율의 계산식과 시세 기준. 비율은 저장된 값이고 다시 계산하지 않는다.

    저장된 비율은 반올림한 값이다. 79.96%는 80.0%로 보이지만 판정은 확인 필요라 반올림이라고 적는다.
    """
    # {:,}는 숫자에 쉼표를 넣는다 (240000000 → 240,000,000)
    text = (
        f"(근저당 채권최고액 {values['maxClaimTotalKrw']:,}원 + 보증금 {values['depositKrw']:,}원)"
        f" ÷ 매매 시세 {values['salePriceKrw']:,}원 = {values['ratioPercent']}%(반올림)입니다."
    )
    scope = SCOPE_LABELS.get(values.get("salePriceScope") or "")
    if scope:
        text += f" 시세는 {scope} 실거래 {values['tradeCount']}건의 중앙값입니다."
        if values.get("areaAdjusted"):
            text += " 면적이 다른 거래는 계약할 집의 면적에 맞춰 계산했습니다."
    if rule_version == RULE_VERSION:  # 예전 규칙으로 만든 보고서에는 지금 기준을 붙이지 않는다
        text += (
            f" {CHECK_NEEDED_FROM}% 이상이면 확인 필요, {SIGNAL_FROM}% 이상이면 위험 신호입니다."
        )
    return text


def _explain(finding: _SavedFinding, title: str, rule_version: str | None) -> str:
    """판정 이유를 문장으로 만든다.

    1) 이유 코드에 정해진 문장이 있으면 그 문장 (건물 용도, 주소 일치, 계산하지 못한 비율)
    2) 계산한 보증금 비율이면 계산식
    3) 등기부 항목이면 못 읽음 / 없음 / N건 있음(왜 조심해야 하는지도). 근저당은 금액 합계도 붙인다
    """
    if finding.reason_code in REASON_TEXTS:
        text = REASON_TEXTS[finding.reason_code]
        use_types = (finding.values or {}).get("useTypes")  # 건물 용도 항목에만 있다
        return f"{text} 확인한 용도: {', '.join(use_types)}" if use_types else text
    if finding.code == "DEPOSIT_RATIO":
        return _deposit_ratio_text(finding.values or {}, rule_version)
    if finding.code in REGISTRY_CODES:
        if finding.level == LEVEL_UNKNOWN:
            return (
                f"등기부에서 {title} 항목을 읽지 못해 있는지 없는지 알 수 없습니다."
                " 등기부 원본을 확인하세요."
            )
        if not finding.evidence:
            return f"등기부에 말소되지 않은 {title} 등기가 없습니다."
        text = f"등기부에 말소되지 않은 {title} 등기가 {len(finding.evidence)}건 있습니다."
        risk = RISK_TEXTS[finding.code]
        if finding.code != "MORTGAGE":
            return f"{text} {risk}"
        total = (finding.values or {}).get("maxClaimTotalKrw")
        if total is None:
            # 금액을 모르는 근저당이 있거나 을구를 끝까지 읽지 못한 경우(risk_rules)
            return f"{text} 금액이나 을구 일부를 읽지 못해 채권최고액 합계는 알 수 없습니다. {risk}"
        return f"{text} 채권최고액은 모두 {total:,}원입니다. {risk}"
    # 모르는 코드. build_answer가 받아서 ReportFormatError로 바꾼다
    raise KeyError(finding.reason_code)


def _finding(saved: _SavedFinding, rule_version: str | None) -> ReportFinding:
    """저장된 항목 하나에 이름·등급 문구·설명·권장 조치를 붙인다."""
    title = FINDING_TITLES[saved.code]
    return ReportFinding(
        code=saved.code,
        title=title,
        level=saved.level,
        level_label=FINDING_LEVEL_LABELS[saved.level],
        reason_code=saved.reason_code,
        explanation=_explain(saved, title, rule_version),
        evidence=[
            FindingEvidence(
                section=SECTION_LABELS[e.section],
                rank_no=e.rank_no,
                registered_at=e.registered_at,
                holder_masked=e.holder_masked,
            )
            for e in saved.evidence
        ],
        action=ACTION_TEXTS[saved.action_key] if saved.action_key else None,
    )


def _summary(report: _SavedData) -> str:
    """저장된 요약 문장 뒤에 등급별 항목 이름과 분석 시점을 붙인다.

    한 항목만 물어도 다른 위험 신호를 알 수 있다. 압류만 묻고 가압류를 놓치지 않게 한다.
    """
    parts = [report.summary_text]
    for level, label in SUMMARY_LABELS.items():
        names = [
            # "위험 신호가 있는 항목: 등기부 주소 일치"로 읽히지 않게 한다
            "등기부 주소 불일치"
            if f.code == "ADDRESS_MATCH" and level == LEVEL_SIGNAL
            else FINDING_TITLES[f.code]
            for f in report.findings
            if f.level == level
        ]
        if names:
            parts.append(f"{label}: {', '.join(names)}.")
    parts.append("위험 신호가 없다는 것이 문제가 없다는 보장은 아닙니다.")
    parts.append(_as_of(report))
    return " ".join(parts)


def _as_of(report: _SavedData) -> str:
    """언제 기준의 결과인지. 등기부를 발급한 뒤에 바뀐 등기는 이 보고서에 없다."""
    analyzed = _korean_date(report.analyzed_at.astimezone(KST))
    if report.issued_date:
        issued = _korean_date(report.issued_date)
        text = f"{issued}에 발급한 등기부를 {analyzed}에 분석한 결과입니다. 발급한 뒤에"
    else:
        text = f"{analyzed}에 분석한 결과입니다. 그 뒤에"
    return f"{text} 바뀐 내용은 들어 있지 않으니, 계약 직전에 등기부를 다시 발급받아 확인하세요."


def _korean_date(day: date) -> str:
    return f"{day.year}년 {day.month}월 {day.day}일"


def build_answer(output: Any, req: ReportQueryRequest) -> ReportQueryResult:
    """저장된 보고서에서 필요한 부분만 골라 ToolResult로 만든다.

    순서: 모양 확인 → 줄 항목 정하기 → 설명 붙이기 → 주소가 다르면 안내 붙이기 → 결과 만들기
    """
    # wanted: 돌려줄 항목의 코드 모음
    # "FINDING:MORTGAGE" → "MORTGAGE". 보증금 비율도 항목 하나다
    wanted = {section.removeprefix("FINDING:") for section in req.requested_sections}
    try:
        saved = _SavedReport.model_validate(output)
        report = saved.data
        if not wanted:
            # 고른 섹션이 없으면 문제가 된 항목(위험 신호·확인 필요·확인 불가)을 모두 준다
            wanted = {f.code for f in report.findings if f.level != LEVEL_NO_SIGNAL}
            wanted.add(ReportSection.UNCHECKED_ITEMS)
        # 등기부 주소가 계약할 집과 다르면 무엇을 물어도 함께 준다. 다른 집의 등기를 계약할 집의
        # 것처럼 답하지 않게 하기 위해서다
        different_address = any(
            f.code == "ADDRESS_MATCH" and f.level == LEVEL_SIGNAL for f in report.findings
        )
        if different_address:
            wanted.add("ADDRESS_MATCH")
        findings = [_finding(f, saved.rule_version) for f in report.findings if f.code in wanted]
        for finding in findings:
            # 확인 불가는 알려 주는 내용이 없어 붙이지 않는다
            if not different_address or finding.level == LEVEL_UNKNOWN:
                continue
            if finding.code == "DEPOSIT_RATIO":
                finding.explanation += RATIO_DIFFERENT_ADDRESS_TEXT
            elif finding.code in REGISTRY_CODES:
                finding.explanation += REGISTRY_DIFFERENT_ADDRESS_TEXT
        # 건물 참고 안내(오피스텔, 지하층 등)도 함께 넣는다
        unchecked = (
            [UNCHECKED_TEXTS[code] for code in (*report.unchecked_items, *report.building_notes)]
            if ReportSection.UNCHECKED_ITEMS in wanted
            else []
        )
        data = ReportData(
            source_result_id=req.source_result_id,
            # 도로명까지만 남긴다. 찾지 못하면 빈 글자 대신 None
            address_masked=mask_address_for_summary(report.address) or None,
            overall_level=report.overall_level,
            overall_level_label=LEVEL_LABELS[report.overall_level],
            summary=_summary(report),
            # 저장값은 UTC다. 그대로 주면 오전에 분석한 결과의 날짜를 하루 전으로 말한다
            report_created_at=report.analyzed_at.astimezone(KST),
            findings=findings,
            unchecked_items=unchecked,
            notices=[notice.text for notice in report.notices],
        )
    except (ValidationError, KeyError, TypeError) as e:
        # 오류 문구에 보고서 값이 들어갈 수 있어 종류만 남긴다
        logger.error(
            "보고서 형식 오류 resultId=%s error=%s", req.source_result_id, type(e).__name__
        )
        raise ReportFormatError from None
    return ReportQueryResult(
        status=ToolResultStatus.OK,
        data=data,
        missing_fields=[],
        warnings=[],
        assumptions=[],
        basis=ResultBasis(evaluation_date=req.execution_context.evaluation_date),
        # 보고서를 만들 때의 버전을 그대로 돌려준다(Tool 명세 5절)
        rule_version=saved.rule_version,
        data_version=saved.data_version,
    )
