"""계약 서류 OCR · 위험 분석 입출력 스키마. (담당: 화영)"""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from pydantic.alias_generators import to_camel


class _CamelModel(BaseModel):
    """JSON은 camelCase, Python 필드는 snake_case로 쓴다."""

    # validate_by_name: 파이썬 코드에서 snake_case 이름으로 값을 넣어도 받아 준다
    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True)


class AddressCandidate(_CamelModel):
    """주소 검색 후보 하나. 화면에 보여 주고, 사용자가 고르면 코드 값을 업로드 요청에 넣는다."""

    road_address: str = Field(description="도로명주소 (표시용)")
    jibun_address: str = Field(description="지번주소 (표시용)")
    building_name: str = Field(description="건물 이름 (표시용). 없으면 빈 문자열")
    zip_code: str = Field(description="우편번호 (표시용)")
    adm_cd: str = Field(description="법정동코드 10자리 (업로드 요청용)")
    mt_yn: str = Field(description="산 여부 0: 대지, 1: 산 (업로드 요청용)")
    bun: str = Field(description="지번 본번 4자리 (업로드 요청용)")
    ji: str = Field(description="지번 부번 4자리 (업로드 요청용)")


class AddressSearchResponse(_CamelModel):
    """주소 검색 결과 한 페이지"""

    items: list[AddressCandidate]
    total_count: int = Field(description="전체 결과 수")
    page: int = Field(description="현재 페이지")


# ---------------------------------------------------------------------------
# 등기부 문서 (ai #61)
# ---------------------------------------------------------------------------


class UploadForm(BaseModel):
    """업로드 폼에서 파일을 뺀 나머지 값. 라우터가 폼에서 받아 검사한 뒤 서비스로 넘긴다."""

    address: str  # 표시용 주소
    deposit: int  # 보증금(원)
    adm_cd: str  # 법정동코드 10자리. 주소 코드 4개(admCd·mtYn·bun·ji)는 주소 검색에서 고른 값
    mt_yn: str  # 산 여부 (0: 대지, 1: 산)
    bun: str  # 지번 본번 4자리
    ji: str  # 지번 부번 4자리
    dong: str | None = None
    ho: str | None = None


class UploadResponse(_CamelModel):
    """업로드 응답(202). 추출은 오래 걸려서 끝날 때까지 기다리지 않고 바로 돌려준다.

    화면은 runId로 추출 진행을 지켜보다가, 끝나면 documentId로 추출값을 조회한다.
    """

    document_id: str  # 업로드 한 건의 번호. 조회·취소·분석에 쓴다
    run_id: str  # 추출 작업 번호. /ai/v1/runs/{runId}/events로 진행을 받는다
    expires_at: str = Field(description="임시 저장 만료 시각 (ISO 8601)")


class DocumentField(_CamelModel):
    """추출 항목 하나 (설계서 4.2절)."""

    key: str
    value: Any = Field(description="항목 값. 목록 항목은 등기 목록, 읽지 못했으면 null")
    source: str = Field(description="PDF_TEXT / OCR / USER")
    status: str = Field(description="EXTRACTED / EMPTY / EDITED")


class DocumentResponse(_CamelModel):
    """추출값 조회 응답 (API 명세 GET /ai/v1/documents/{documentId})."""

    status: str = Field(
        description="EXTRACTING / REVIEW / ANALYZING / ANALYZED / FAILED / CANCELLED"
    )
    fields: list[DocumentField]
    warnings: list[str]
    missing_required: list[str] = Field(description="비어 있는 필수 항목 key")
    issued_date_warning: bool = Field(description="발급 1개월 초과")
    expires_at: str
    failure_code: str | None = Field(default=None, description="FAILED일 때 이유")


# ---------------------------------------------------------------------------
# 추출값 확인·수정 (ai #63)
# ---------------------------------------------------------------------------


def _blank_to_none(value: Any) -> Any:
    """입력칸을 비우면 빈 문자열이 온다. "값 없음"(null)과 같게 다룬다."""
    if isinstance(value, str):
        return value.strip() or None
    return value


# 타입 별칭
# BeforeValidator: Pydantic의 타입 변환 및 검증 전에 실행할 사용자 정의 함수 지정
_Text = Annotated[str | None, Field(max_length=200), BeforeValidator(_blank_to_none)]
_Date = Annotated[date | None, BeforeValidator(_blank_to_none)]


class RegistryEntry(_CamelModel):
    """등기 한 건 (설계서 4.1절). 모르는 칸은 비워 둘 수 있다."""

    rank_no: _Text = Field(default=None, description="순위번호 (예: 3, 3-1)")
    registered_at: _Date = Field(default=None, description="접수일 (YYYY-MM-DD)")
    holder: _Text = Field(default=None, description="권리자 이름")
    holder_type: Literal["PERSON", "CORPORATION"] | None = None


class MortgageEntry(RegistryEntry):
    """근저당 한 건. 채권최고액이 더 있다."""

    max_claim_krw: int | None = Field(
        default=None, ge=0, le=1_000_000_000_000, strict=True, description="채권최고액(원)"
    )


# 특정 항목(key)의 값을 수정하기 위한 데이터 모델
# 항목 key마다 값의 형식이 다르다. value는 꼭 보내야 하고, null은 "비움"이다
class TextFieldUpdate(BaseModel):
    key: Literal["uniqueNo", "address", "buildingUse"]
    value: _Text


class IssuedDateUpdate(BaseModel):
    key: Literal["issuedDate"]
    value: _Date


class AreaUpdate(BaseModel):
    key: Literal["exclusiveArea"]
    value: float | None = Field(gt=0, le=100_000, strict=True, description="전용면적(㎡)")


class EntriesUpdate(BaseModel):
    key: Literal[
        "owners",
        "provisionalSeizures",
        "seizures",
        "auctions",
        "trusts",
        "provisionalRegistrations",
        "jeonseRights",
        "leaseRegistrations",
    ]
    value: list[RegistryEntry] | None = Field(max_length=100, description="빈 목록은 해당 없음")


class MortgagesUpdate(BaseModel):
    key: Literal["mortgages"]
    value: list[MortgageEntry] | None = Field(max_length=100, description="빈 목록은 해당 없음")


# FieldUpdate는 서로 다른 데이터 형식을 가진 여러 수정 요청 모델을 하나로 묶고,
# key라는 식별자를 이용해 Pydantic이 올바른 모델을 자동으로 선택하도록 만든 타입 별칭
FieldUpdate = Annotated[
    TextFieldUpdate | IssuedDateUpdate | AreaUpdate | EntriesUpdate | MortgagesUpdate,
    Field(discriminator="key"),
]


class UpdateFieldsRequest(_CamelModel):
    """여러 필드의 수정 내용을 하나의 JSON 요청으로 묶어서 서버에 전달하는 일괄 수정 요청 모델

    확인·수정 요청. 보낸 항목만 바꾸고, 보내지 않은 항목은 그대로 둔다.
    GET으로 받은 fields[]를 고쳐서 그대로 보내도 된다. source·status는 서버가 정하므로 무시한다.
    """

    fields: list[FieldUpdate] = Field(min_length=1, max_length=50)


class UpdateFieldsResponse(_CamelModel):
    """확인·수정 응답 (API 명세 PUT /ai/v1/documents/{documentId}/fields)."""

    missing_required: list[str] = Field(description="비어 있는 필수 항목 key")
    issued_date_warning: bool = Field(description="발급 1개월 초과")


class AnalyzeRequest(_CamelModel):
    """분석 진행 요청. JSON은 conversationId?, inputComponentId? (탭에서 누르면 둘 다 없다)."""

    # 대화에서 눌렀으면 그 대화. 결과 카드를 붙일 곳
    # 길이는 Spring과 같다. 여기서 막지 않으면 분석을 다 하고 저장할 때 실패한다
    # 대화방 번호
    conversation_id: str | None = Field(default=None, max_length=30)
    # 버튼을 누른 입력 카드(RiskReviewCard). 이 카드가 있는 메시지에 결과 카드를 붙인다
    input_component_id: str | None = Field(default=None, max_length=30)


class AnalyzeResponse(_CamelModel):
    """분석 시작 응답(202). 분석이 끝날 때까지 기다리지 않고 작업 번호만 돌려준다.

    화면은 /ai/v1/runs/{runId}/events를 열어 진행을 받고, 끝나면(done) 결과를 가져온다.
    다른 실행 API와 달리 응답에 이벤트 주소(eventsUrl)가 없어서 화면이 주소를 직접 만든다
    (API 명세 137행).
    """

    run_id: str  # 분석 작업 번호
