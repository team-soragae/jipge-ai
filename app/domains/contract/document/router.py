"""등기부 API. (ai #61, 담당: 화영)

경로는 API 명세대로 /ai/v1/documents다. 계약 공개 라우터(contract/public_router.py)에 포함된다.
app/api/documents.py에 있던 소민 M1 목업을 옮겨 실제 구현으로 바꿨다.

- POST   /documents                       업로드 + 추출 시작 → 202 {documentId, runId, expiresAt}
- GET    /documents/{documentId}          추출값 조회 (본인, 만료 410)
- PUT    /documents/{documentId}/fields   확인·수정한 값 저장 (본인, 확인 단계에서만)
- POST   /documents/{documentId}/analyze  "분석 진행" → 202 {runId} (결과는 아직 목업, #63)
- DELETE /documents/{documentId}          취소. 추출값 즉시 삭제 → 204
실행 이벤트는 탭 실행과 같은 GET /runs/{runId}/events로 받는다.
근거: API 명세 v2.1 등기부등본 절, OCR·위험분석 설계서 2·4·6·11절.

이 파일은 HTTP만 맡는다: 폼·경로 값 받기, 회원 확인, Valkey 연결 꺼내기, 응답 돌려주기.
Valkey는 진입점인 이 라우터에서 get_valkey()로 꺼내 서비스에 넘긴다(AGENTS.md 3절).
순서와 상태 변경은 service.py에 있다.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, Request, Response, UploadFile

from app.clients.valkey import get_valkey
from app.domains.contract.document import service
from app.domains.contract.member import require_member, session_token
from app.domains.contract.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    DocumentResponse,
    UpdateFieldsRequest,
    UpdateFieldsResponse,
    UploadForm,
    UploadResponse,
)

# contract 태그는 이 라우터를 포함하는 public_router.py에서 설정한다.
# API 엔드포인트를 등록하고 관리할 라우터 생성
router = APIRouter()


@router.post("/documents", status_code=202, response_model=UploadResponse)
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,  # 응답 전송 후 실행할 백그라운드 작업 등록
    file: Annotated[UploadFile, File(description="등기부 PDF·JPG·PNG, 10MB 이하")],
    address: Annotated[str, Form(min_length=1, max_length=200, description="표시용 주소")],
    deposit: Annotated[int, Form(ge=0, le=1_000_000_000_000, description="보증금(원)")],
    adm_cd: Annotated[str, Form(alias="admCd", pattern=r"^\d{10}$", description="법정동코드")],
    mt_yn: Annotated[
        str, Form(alias="mtYn", pattern=r"^[01]$", description="산 여부 (0: 대지, 1: 산)")
    ],
    bun: Annotated[str, Form(pattern=r"^\d{4}$", description="지번 본번 4자리")],
    ji: Annotated[str, Form(pattern=r"^\d{4}$", description="지번 부번 4자리")],
    dong: Annotated[str | None, Form(max_length=20)] = None,
    ho: Annotated[str | None, Form(max_length=20)] = None,
) -> UploadResponse:
    """등기부 업로드 + 추출 시작. 주소 코드는 주소 검색(/addresses)에서 고른 값이다.

    주소 코드 4개(admCd·mtYn·bun·ji)는 필수다. 건축물대장·시세 표 조회에 쓴다.
    하나라도 빠지거나 형식이 틀리면 FastAPI가 422로 막는다.
    """
    # 회원 확인을 가장 먼저 한다. 실패하면 작업(run:* 키)이 생기지 않는다
    subject = await require_member(request)
    form = UploadForm(
        address=address,
        deposit=deposit,
        adm_cd=adm_cd,
        mt_yn=mt_yn,
        bun=bun,
        ji=ji,
        dong=dong,
        ho=ho,
    )
    return await service.upload_document(get_valkey(), subject["id"], file, form, background_tasks)


@router.get("/documents/{document_id}", response_model=DocumentResponse)
async def get_document(document_id: str, request: Request) -> DocumentResponse:
    """추출값 조회. 본인 문서만, 만료되면 410 DOCUMENT_EXPIRED."""
    subject = await require_member(request)
    return await service.get_document(get_valkey(), document_id, subject["id"])


@router.put("/documents/{document_id}/fields", response_model=UpdateFieldsResponse)
async def update_document_fields(
    document_id: str, body: UpdateFieldsRequest, request: Request
) -> UpdateFieldsResponse:
    """확인·수정한 값 저장. 보낸 항목만 바꾼다. 확인 단계가 아니면 409 DOCUMENT_NOT_EDITABLE."""
    subject = await require_member(request)
    return await service.update_fields(get_valkey(), document_id, subject["id"], body)


@router.delete("/documents/{document_id}", status_code=204)
async def cancel_document(document_id: str, request: Request) -> Response:
    """취소. 추출값을 즉시 지운다. 분석 중이면 409 DOCUMENT_NOT_EDITABLE."""
    subject = await require_member(request)
    await service.cancel_document(get_valkey(), document_id, subject["id"])
    return Response(status_code=204)


@router.post(
    "/documents/{document_id}/analyze",
    status_code=202,
    response_model=AnalyzeResponse,
)
async def analyze_document(
    document_id: str,
    body: AnalyzeRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> AnalyzeResponse:
    """ "분석 진행" 버튼. 실행을 시작하고 runId를 돌려준다. 회원만 쓴다(설계서 2절).

    필수 항목(발급일·주소·소유자)이 비어 있으면 422 REQUIRED_FIELDS_MISSING.
    """
    subject = await require_member(request)  # 실패하면 작업(run:* 키)이 생기지 않는다
    return await service.analyze_document(
        get_valkey(), document_id, body, subject["id"], session_token(request), background_tasks
    )
