"""계약 서류 OCR · 위험 분석 입출력 스키마. (담당: 화영)"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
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


class AnalyzeRequest(_CamelModel):
    """분석 진행 요청. JSON은 conversationId?·salePriceOverride? (둘 다 안 보내도 된다)."""

    conversation_id: str | None = None  # 대화에서 눌렀으면 그 대화. 결과 카드를 붙일 곳
    sale_price_override: int | None = None  # 시세가 없을 때 사용자가 넣은 매매가(원). 설계서 6절


class AnalyzeResponse(_CamelModel):
    """분석 시작 응답(202). 분석이 끝날 때까지 기다리지 않고 작업 번호만 돌려준다.

    화면은 /ai/v1/runs/{runId}/events를 열어 진행을 받고, 끝나면(done) 결과를 가져온다.
    다른 실행 API와 달리 응답에 이벤트 주소(eventsUrl)가 없어서 화면이 주소를 직접 만든다
    (API 명세 137행).
    """

    run_id: str  # 분석 작업 번호
