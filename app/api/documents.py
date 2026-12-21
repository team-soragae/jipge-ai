"""등기부 API (M1 목업). (Part: 에이전트 / 담당: 소민)

M1 점검(위험분석 탭 S08)이 실제 서버로 한 바퀴 돌도록 세 개만 목업으로 둔다.
- POST /documents → 202 {documentId, runId, expiresAt}. 파일은 받기만 하고 OCR은 하지 않는다
- GET /documents/{documentId} → 추출값 목업 (화영 #94 목업을 API 응답 모양으로 바꿔서)
- POST /documents/{documentId}/analyze → 202 {runId}. 목업 보고서를 Spring에 저장한다
실행 이벤트는 탭 실행과 같은 GET /runs/{runId}/events로 받는다.
근거: API 명세 v2.0 134~140행, OCR·위험분석 설계서 2·4·9.4절.

실제 업로드·추출값 조회·수정·취소는 화영 담당이다(WBS 160·162행).
화영이 실제 문서 API를 만들면 이 파일의 목업을 그쪽 것으로 바꾼다.
문서 저장소가 없어서 모든 documentId를 같은 목업 문서로 본다.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, File, Form, Request, UploadFile, status
from ulid import ULID

from app.api.agent import CamelModel
from app.api.runs import publish_run_error, start_run, subject_from_jwt
from app.api.streams import publish_event
from app.clients import spring
from app.core.exceptions import JipgeError
from app.domains.contract.mocks import load_registry_extract
from app.tools.mock_results import load_mock_result

router = APIRouter(tags=["documents"])

logger = logging.getLogger(__name__)


MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB (REQ-039, D-24)
ALLOWED_CONTENT_TYPES = {"application/pdf", "image/jpeg", "image/png"}  # PDF·JPG·PNG
DOCUMENT_TTL = timedelta(hours=1)  # 원본·추출값 보관 1시간 (D-19)

# 설계서 4.1절 항목 순서. 목록 항목은 빈 목록이면 "해당 없음"이다(4.2절)
SCALAR_KEYS = ["issuedDate", "uniqueNo", "address", "buildingUse", "exclusiveArea"]
LIST_KEYS = [
    "owners",
    "provisionalSeizures",
    "seizures",
    "auctions",
    "trusts",
    "provisionalRegistrations",
    "mortgages",
    "jeonseRights",
    "leaseRegistrations",
]
REQUIRED_KEYS = ["issuedDate", "address", "owners"]  # 분석 진행에 필요한 항목 (REQ-042)
# 화영 목업 entries[].purpose → 설계서 4.1절 목록 key
PURPOSE_TO_KEY = {
    "OWNERSHIP_TRANSFER": "owners",
    "TRUST": "trusts",
    "MORTGAGE": "mortgages",
    "PROVISIONAL_SEIZURE": "provisionalSeizures",
    "SEIZURE": "seizures",
    "AUCTION": "auctions",
    "PROVISIONAL_REGISTRATION": "provisionalRegistrations",
    "JEONSE_RIGHT": "jeonseRights",
    "LEASE_REGISTRATION": "leaseRegistrations",
}


class FileTooLargeError(JipgeError):
    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    code = "FILE_TOO_LARGE"
    message = "10MB 이하 파일만 올릴 수 있습니다."


class UnsupportedFileTypeError(JipgeError):
    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    code = "UNSUPPORTED_FILE_TYPE"
    message = "지원하지 않는 파일 형식입니다. PDF, JPG, PNG 파일을 올려주세요."


class UploadResponse(CamelModel):
    """업로드 202 응답. JSON은 documentId·runId·expiresAt."""

    document_id: str
    run_id: str
    expires_at: str


def _require_member(request: Request) -> dict[str, str]:
    """회원만 쓴다(설계서 2절). 쿠키의 JWT로 subject를 만든다. 없으면 401."""
    jwt = request.cookies.get(spring.get_spring_settings().session_cookie_name)
    return subject_from_jwt(jwt)


@router.post("/documents", status_code=202, response_model=UploadResponse)
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    address: str = Form(...),
    deposit: int = Form(...),
) -> UploadResponse:
    """등기부 업로드 + 추출 시작 (M1 목업). 파일 형식·크기만 보고 내용은 읽지 않는다."""
    _require_member(request)
    try:
        # 확인은 Stream보다 먼저 한다. 실패하면 run:* 키가 생기지 않는다
        if file.content_type not in ALLOWED_CONTENT_TYPES:
            raise UnsupportedFileTypeError()
        if file.size is not None and file.size > MAX_UPLOAD_BYTES:
            raise FileTooLargeError()
    finally:
        # TODO(화영): 원본을 임시 저장소에 1시간 두고 OCR을 돌린다. M1은 저장하지 않고 버린다
        await file.close()
    # address·deposit은 M1에서 쓰지 않는다(화면이 보내는 형식만 맞춘다). 주소는 로그에 남기지 않는다

    document_id = f"doc_{ULID()}"
    expires_at = (datetime.now(UTC) + DOCUMENT_TTL).isoformat(timespec="seconds")
    run_id, key = await start_run("등기부를 읽고 있어요")
    background_tasks.add_task(_finish_extract, key)
    return UploadResponse(document_id=document_id, run_id=run_id, expires_at=expires_at)


async def _finish_extract(key: str) -> None:
    """목업 추출을 바로 끝낸다. 화면은 done을 받으면 GET /documents/{id}로 추출값을 읽는다.

    [확인] 추출 실행의 done data 형식은 명세에 없다. 프론트 목업과 같이 빈 객체를 보낸다.
    """
    await publish_event(key, "done", {})


@router.get("/documents/{document_id}")
async def get_document(document_id: str, request: Request) -> dict[str, Any]:
    """추출값 조회 (M1 목업). 응답 모양은 API 명세 135행, 항목은 설계서 4.1·4.2절.

    [확인] 화영 목업(registry_extract.json)은 extracted.entries 모양이라 API 응답과 다르다.
    여기서 fields[] 모양으로 바꿔서 돌려준다.
    """
    # TODO(화영): documentId가 있는지·본인 것인지·만료(410 DOCUMENT_EXPIRED) 확인
    _require_member(request)
    mock = load_registry_extract()
    fields = _to_fields(mock["extracted"])
    missing = [f["key"] for f in fields if f["key"] in REQUIRED_KEYS and f["status"] == "EMPTY"]
    return {
        "status": mock["status"],
        "fields": fields,
        "warnings": [],
        "missingRequired": missing,
        "issuedDateWarning": False,  # 발급 1개월 초과 경고. 목업 발급일은 최근이다
        "expiresAt": mock["expiresAt"],
    }


def _to_fields(extracted: dict[str, Any]) -> list[dict[str, Any]]:
    """화영 목업 extracted → 설계서 4.2절 fields[] (M1 목업 변환).

    - 값이 있으면 EXTRACTED, 없으면 EMPTY(읽지 못함). 목록은 빈 목록 + EXTRACTED = 해당 없음
    - holderType은 목업에 없어서 이름이 가려진 모양(*)이면 PERSON, 아니면 CORPORATION으로 둔다
    """
    lists: dict[str, list[dict[str, Any]]] = {k: [] for k in LIST_KEYS}
    for entry in extracted.get("entries", []):
        list_key = PURPOSE_TO_KEY.get(entry["purpose"])
        if list_key is None:
            continue
        holder = entry["holderMasked"]
        item = {
            "rankNo": entry["rankNo"],
            "registeredAt": entry["registeredAt"],
            "holder": holder,
            "holderType": "PERSON" if "*" in holder else "CORPORATION",
        }
        if "maxClaimKrw" in entry:
            item["maxClaimKrw"] = entry["maxClaimKrw"]
        lists[list_key].append(item)

    fields = []
    for key in SCALAR_KEYS:
        value = extracted.get(key)
        fields.append(
            {
                "key": key,
                "value": value,
                "source": "PDF_TEXT",
                "status": "EXTRACTED" if value is not None else "EMPTY",
            }
        )
    for key in LIST_KEYS:
        fields.append(
            {"key": key, "value": lists[key], "source": "PDF_TEXT", "status": "EXTRACTED"}
        )
    return fields


class AnalyzeRequest(CamelModel):
    """분석 진행 요청. JSON은 conversationId?·salePriceOverride? (둘 다 안 보내도 된다)."""

    conversation_id: str | None = None  # 대화에서 눌렀으면 그 대화. 결과 카드를 붙일 곳
    sale_price_override: int | None = None  # 시세가 없을 때 사용자가 넣은 매매가(원). 설계서 6절


class AnalyzeResponse(CamelModel):
    """202 응답. JSON은 runId 하나. 탭 실행과 달리 eventsUrl이 없다(API 명세 137행).

    화면은 /ai/v1/runs/{runId}/events를 연다.
    """

    run_id: str


async def _run_analyze(
    key: str, document_id: str, body: AnalyzeRequest, subject: dict[str, str]
) -> None:
    """응답 뒤에 실행한다. 목업 보고서 → Spring 저장(runs/complete + riskAnalysis) → done.

    runs.py _run_tool과 같은 흐름이다. 다른 점은 이력 목록용 riskAnalysis를 같이 보내는 것.
    """
    try:
        # M1 목업 두 개 (모두 합성 데이터)
        # [확인] 화영의 analyze_risk ToolResult 형식이 아직 없다.
        #   M1은 카드 목업의 props를 output으로 쓴다
        report_output = load_mock_result("contract_risk_report_card")["props"]
        # 사용자가 확인한 추출값. 실제로는 PUT /documents/{id}/fields로 고친 값이다(화영 #94 목업)
        confirmed = load_registry_extract()["extracted"]

        result_id = f"res_{ULID()}"
        report = {
            "subject": subject,
            "conversationId": body.conversation_id,
            "results": [
                {
                    "resultId": result_id,
                    "tool": "analyze_risk",  # 공통 Tool 계약 7.3절 저장 이름
                    # analysis_results.input = 계산 입력 전체 (backend ResultPayload 주석)
                    "input": {
                        "documentId": document_id,
                        "confirmedData": confirmed,
                        "salePriceOverride": body.sale_price_override,
                    },
                    "output": report_output,
                }
            ],
            "riskAnalysis": _risk_analysis(result_id, report_output, confirmed),
            # components(카드)는 보내지 않는다. Spring이 M1에서 저장하지 않는다(RunService 주석)
            # [확인] 설계서 9.4절은 components[]로 보내자고 제안했다.
            #   대화에서 누른 경우 카드를 어디 붙일지는 명세에 없다
        }
        completed = await spring.complete_run(report)
        await publish_event(key, "done", {"resultId": completed["resultIds"][0]})
    except Exception as exc:
        # 주소·소유자 등 추출값은 로그에 남기지 않는다(설계서 11.1, NFR-017)
        logger.exception("등기부 분석 실패 documentId=%s", document_id)
        await publish_run_error(key, exc)
    # TODO: 분석이 끝나면(성공·실패 모두) 원본·추출값을 지운다(설계서 2절 B7).
    #   문서 저장소(화영)가 생기면 붙인다


def _risk_analysis(
    result_id: str, output: dict[str, Any], confirmed: dict[str, Any]
) -> dict[str, Any]:
    """이력 목록용 요약(risk_analyses 한 행). 형식은 backend RunCompleteRequest.RiskAnalysisPayload.

    보고서 이름과 Spring 이름이 다르다: depositKrw → deposit, counts.* → *Count.
    """
    counts = output["counts"]
    return {
        "resultId": result_id,  # results[]의 resultId와 같아야 한다. 다르면 Spring이 422
        "addressMasked": output["addressMasked"],
        "deposit": output["depositKrw"],
        "issuedDate": output["issuedDate"],
        "overallLevel": output["overallLevel"],  # NO_SIGNAL·CHECK_NEEDED·SIGNAL (backend RiskLevel)
        "signalCount": counts["signal"],
        "checkCount": counts["checkNeeded"],
        "unknownCount": counts["unknown"],
        "confirmedData": confirmed,
    }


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
    """ "분석 진행" 버튼. 실행을 시작하고 runId를 돌려준다. 회원만 쓴다(설계서 2절)."""
    # TODO(M1 목업): 아래는 문서 저장소(화영)가 생기면 붙인다
    #   - documentId가 있는지, 본인 것인지 확인 (지금은 아무 id나 받는다)
    #   - 필수 항목(발급일·주소·소유자) 검사 → 422 REQUIRED_FIELDS_MISSING (명세 137행, REQ-042)
    subject = _require_member(request)  # Stream보다 먼저. 401이면 run:* 키가 생기지 않는다

    run_id, key = await start_run("등기부를 분석하고 있어요")
    background_tasks.add_task(_run_analyze, key, document_id, body, subject)

    return AnalyzeResponse(run_id=run_id)
