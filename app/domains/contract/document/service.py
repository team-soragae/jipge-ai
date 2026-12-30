"""등기부 서비스: 업로드·추출·조회·확인·취소·분석 흐름. (ai #61, 담당: 화영 / 분석 흐름: 소민 M1)

라우터(router.py)는 HTTP만 맡고, 순서와 상태 변경은 여기서 한다.
저장·검사는 같은 폴더의 부품을 부른다.
- upload.py   파일 크기·형식 검사
- store.py    Valkey 임시 저장소(암호화, 1시간)
- extract.py  추출(지금은 mock, #60에서 OCR)
- fields.py   필수 항목·발급일 검사, 저장할 값 거르기, 사용자가 고친 값 반영

Valkey 연결(Redis)은 라우터가 get_valkey()로 꺼내 인자로 넘긴다(AGENTS.md 3절).
주소·소유자 등 추출값과 파일 내용은 로그에 남기지 않는다(설계서 11.1, NFR-017).
"""

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import BackgroundTasks, UploadFile, status
from redis.asyncio import Redis
from ulid import ULID

from app.api.runs import publish_run_error, start_run
from app.api.streams import publish_event
from app.clients import spring
from app.core.exceptions import DomainError, JipgeError
from app.domains.contract.document import store
from app.domains.contract.document.extract import extract_fields
from app.domains.contract.document.fields import (
    apply_updates,
    issued_date_warning,
    keep_known_fields,
    missing_required,
)
from app.domains.contract.document.upload import read_upload
from app.domains.contract.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    DocumentField,
    DocumentResponse,
    UpdateFieldsRequest,
    UpdateFieldsResponse,
    UploadForm,
    UploadResponse,
)
from app.tools.mock_results import load_mock_result

logger = logging.getLogger(__name__)

# 발급일 경고는 한국 날짜 기준. 한국은 서머타임이 없어서 +9시간 고정으로 충분하다.
# ZoneInfo("Asia/Seoul")는 Windows에서 tzdata 패키지가 없으면 실패해서 쓰지 않는다
KST = timezone(timedelta(hours=9))


class DocumentNotEditableError(JipgeError):
    """지금 상태에서 할 수 없는 요청일 때(예: 분석 중 취소).

    [확인] 명세에 없는 코드다. API 명세 오류 코드 표에 추가 요청(현식)
    """

    status_code = status.HTTP_409_CONFLICT
    code = "DOCUMENT_NOT_EDITABLE"
    message = "지금 서류 상태에서는 할 수 없는 요청이에요."


class RequiredFieldsMissingError(DomainError):
    """발급일·주소·소유자 없이 분석을 요청했을 때(REQ-042). detail에 비어 있는 항목을 담는다."""

    code = "REQUIRED_FIELDS_MISSING"
    message = "필수 항목을 입력하면 분석할 수 있어요."


def _today() -> date:
    return datetime.now(KST).date()


# ---------------------------------------------------------------------------
# 업로드 + 추출
# ---------------------------------------------------------------------------


async def upload_document(
    valkey: Redis,
    owner_id: str,
    file: UploadFile,
    form: UploadForm,
    background_tasks: BackgroundTasks,
) -> UploadResponse:
    """업로드를 받아 기록을 만들고, 추출은 응답 뒤에 돌린다.

    순서: 파일 검사 → 기록 저장 → 작업 번호 → 추출 예약.
    검사에 실패하면 작업(run:* 키)을 만들지 않는다. 폼 값(주소 코드 등)은 라우터에서 이미 검사 완료
    """

    content, file_type = await read_upload(file)

    document_id = store.new_document_id()
    upload_input = {
        "address": form.address,
        "deposit": form.deposit,
        # 건축물대장·시세 표 조회에 쓰는 주소 코드(주소 검색에서 고른 값)
        "addressCode": {"admCd": form.adm_cd, "mtYn": form.mt_yn, "bun": form.bun, "ji": form.ji},
        "dong": form.dong,
        "ho": form.ho,
    }
    expires_at = await store.create(valkey, document_id, owner_id, upload_input)
    run_id, key = await start_run("등기부를 읽고 있어요")
    background_tasks.add_task(
        extract_document, valkey, key, document_id, owner_id, content, file_type
    )
    logger.info(
        "등기부 업로드 documentId=%s type=%s bytes=%d", document_id, file_type, len(content)
    )
    return UploadResponse(document_id=document_id, run_id=run_id, expires_at=expires_at)


async def extract_document(
    valkey: Redis, key: str, document_id: str, owner_id: str, content: bytes, file_type: str
) -> None:
    """응답 뒤에 실행한다. 추출 → 추출값 저장 → done.

    추출에 실패하면 FAILED(OCR_FAILED)로 남긴다. 화면은 done을 받으면 GET으로 상태를 읽는다.
    원본(content)은 메모리에만 있고 이 함수가 끝나면 버려진다.
    [확인] 추출 실행의 done data 형식은 명세에 없다. 프론트 목업과 같이 빈 객체를 보낸다.
    """
    try:
        try:
            # 정해진 항목만 남긴다(판독 원문 등은 저장하지 않음)
            fields = keep_known_fields(await extract_fields(content, file_type))
            failed = False
        except Exception as exc:
            # OCR 오류 메시지에 판독한 글자가 섞일 수 있어 예외 종류만 남긴다(NFR-017)
            logger.error("등기부 추출 실패 documentId=%s error=%s", document_id, type(exc).__name__)
            fields, failed = [], True

        # 추출이 끝난 뒤에 읽는다. 추출(OCR)은 오래 걸려서 그 사이 취소됐을 수 있다
        # 이 시점에 저장된 상태는 아직 EXTRACTING이다(추출은 끝났지만 결과는 아래에서 저장)
        # EXTRACTING이면 그 사이 아무도 상태를 바꾸지 않은 것이라 결과를 저장하고,
        # 취소 등으로 바뀌었으면 덮어쓰지 않는다
        document = await store.load(valkey, document_id, owner_id)
        if document["status"] != store.STATUS_EXTRACTING:
            # 추출 도중 취소됨. 취소하면 추출값을 지우기로 했으니 저장하지 않는다(REQ-045)
            logger.info("추출 중 취소된 문서 documentId=%s", document_id)
        else:
            if failed:
                document["status"] = store.STATUS_FAILED
                document["failureCode"] = store.FAILURE_OCR
            else:
                document["fields"] = fields
                document["status"] = store.STATUS_REVIEW
            # 그 사이 만료됐으면 저장하지 않는다(키를 다시 만들지 않음)
            await store.save(valkey, document)
    except JipgeError:
        # 추출 도중 만료된 문서. 저장할 곳이 없으니 이벤트만 끝낸다
        logger.info("추출 중 문서가 사라짐 documentId=%s", document_id)
    except Exception as exc:
        # Valkey 연결 오류 등. 화면이 done을 끝없이 기다리지 않게 error 이벤트를 보낸다
        logger.error("추출값 저장 실패 documentId=%s error=%s", document_id, type(exc).__name__)
        await publish_run_error(key, exc)
        return
    await publish_event(key, "done", {})


# ---------------------------------------------------------------------------
# 조회·취소
# ---------------------------------------------------------------------------


async def get_document(valkey: Redis, document_id: str, owner_id: str) -> DocumentResponse:
    """추출값 조회. 본인 문서만, 만료되면 410 DOCUMENT_EXPIRED.

    필수 항목·발급일 검사는 사용자가 확인할 단계(REVIEW)에서만 한다.
    """
    document = await store.load(valkey, document_id, owner_id)
    fields = document["fields"]
    reviewing = document["status"] == store.STATUS_REVIEW
    return DocumentResponse(
        status=document["status"],
        fields=[DocumentField(**f) for f in fields],
        warnings=document["warnings"],
        missing_required=missing_required(fields) if reviewing else [],
        issued_date_warning=issued_date_warning(fields, _today()) if reviewing else False,
        expires_at=document["expiresAt"],
        failure_code=document["failureCode"],
    )


async def update_fields(
    valkey: Redis, document_id: str, owner_id: str, body: UpdateFieldsRequest
) -> UpdateFieldsResponse:
    """사용자가 확인·수정한 값을 임시 저장소에 저장한다(REQ-041).

    확인할 단계(REVIEW)에서만 고칠 수 있다. 필수 항목이 비어도 저장은 되고, 분석할 때 막는다.
    """
    # valkey에서 기존 문서 가져오기
    document = await store.load(valkey, document_id, owner_id)
    # 수정 가능한 상태가 아닌 경우
    if document["status"] != store.STATUS_REVIEW:
        raise DocumentNotEditableError()

    # 수정 요청 데이터를 딕셔너리로 변환
    updates = {
        item["key"]: item["value"] for item in body.model_dump(mode="json", by_alias=True)["fields"]
    }
    # 기존 데이터에 수정 내용 반영
    fields = apply_updates(document["fields"], updates)
    # 저장소에는 정해진 항목·키만 넣는다(추출값을 저장할 때와 같은 규칙)
    document["fields"] = keep_known_fields(fields)
    # valkey에 수정된 문서 저장
    if not await store.save(valkey, document):
        raise store.DocumentExpiredError()  # 읽고 저장하는 사이에 만료됨
    return UpdateFieldsResponse(
        missing_required=missing_required(document["fields"]),
        issued_date_warning=issued_date_warning(document["fields"], _today()),
    )


async def cancel_document(valkey: Redis, document_id: str, owner_id: str) -> None:
    """취소. 입력값·추출값을 즉시 지우고 CANCELLED 상태만 남긴다(REQ-045).

    분석 중(ANALYZING)에는 취소할 수 없다. 분석이 끝나면 어차피 추출값을 지운다.
    """
    document = await store.load(valkey, document_id, owner_id)
    if document["status"] == store.STATUS_ANALYZING:
        raise DocumentNotEditableError()
    await store.close(valkey, document, store.STATUS_CANCELLED)


# ---------------------------------------------------------------------------
# 분석 진행 (검사는 실제, 분석 결과는 아직 M1 목업)
# ---------------------------------------------------------------------------


async def analyze_document(
    valkey: Redis,
    document_id: str,
    body: AnalyzeRequest,
    owner_id: str,
    jwt: str | None,
    background_tasks: BackgroundTasks,
) -> AnalyzeResponse:
    """분석할 수 있는 서류인지 확인하고, 작업 번호를 만든다. 분석은 응답 뒤에 돌린다.

    화면의 버튼이 막혀 있어도 서버에서 다시 검사한다(REQ-042). 막히면 작업을 만들지 않는다.
    jwt: 세션 JWT. Spring 실행 접수에 쓴다. 약관 동의 전이면 Spring의 403이 그대로 화면에 간다.
    """
    # 서류를 꺼내서 본인 확인
    document = await store.load(valkey, document_id, owner_id)
    # 값을 다 추출한 상태
    if document["status"] != store.STATUS_REVIEW:
        raise DocumentNotEditableError()
    if missing := missing_required(document["fields"]):
        raise RequiredFieldsMissingError(detail={"missingRequired": missing})
    # 실행 토큰을 받는다. 결과를 저장할 때 subject와 같이 돌려줘야 한다(운영에서 없으면 403)
    accepted = await spring.accept_run(jwt)

    run_id, key = await start_run("등기부를 분석하고 있어요")
    background_tasks.add_task(_run_analyze, key, document_id, body, accepted)
    return AnalyzeResponse(run_id=run_id)


async def _run_analyze(
    key: str, document_id: str, body: AnalyzeRequest, accepted: dict[str, Any]
) -> None:
    """응답 뒤에 실행한다. 목업 보고서 → Spring 저장(runs/complete + riskAnalysis) → done.

    runs.py _run_tool과 같은 흐름이다. 다른 점은 이력 목록용 riskAnalysis를 같이 보내는 것.
    accepted는 Spring 실행 접수 응답이다. subject와 runToken을 저장할 때 그대로 돌려준다.
    """
    try:
        # M1 목업 두 개 (모두 합성 데이터)
        # [확인] 화영의 analyze_risk ToolResult 형식이 아직 없다.
        #   M1은 카드 목업의 props를 output으로 쓴다
        report_output = load_mock_result("contract_risk_report_card")["props"]
        # 사용자가 확인한 추출값. 아직 목업이다. #63에서 저장소의 확인값(마스킹)으로 바꾼다
        confirmed = {"fields": load_mock_result("contract_registry_document")["fields"]}

        result_id = f"res_{ULID()}"
        report = {
            "subject": accepted["subject"],
            "conversationId": body.conversation_id,
            "results": [
                {
                    "resultId": result_id,
                    "tool": "analyze_risk",  # 공통 Tool 계약 7.3절 저장 이름
                    # analysis_results.input = 계산 입력 전체 (backend ResultPayload 주석)
                    "input": {
                        "documentId": document_id,
                        "confirmedData": confirmed,
                    },
                    "output": report_output,
                }
            ],
            "riskAnalysis": _risk_analysis(result_id, report_output, confirmed),
            # components(카드)는 보내지 않는다. Spring이 M1에서 저장하지 않는다(RunService 주석)
            # [확인] 설계서 9.4절은 components[]로 보내자고 제안했다.
            #   대화에서 누른 경우 카드를 어디 붙일지는 명세에 없다
        }
        completed = await spring.complete_run(report, accepted["runToken"])
        await publish_event(key, "done", {"resultId": completed["resultIds"][0]})
    except Exception as exc:
        # 주소·소유자 등 추출값은 로그에 남기지 않는다(설계서 11.1, NFR-017)
        logger.exception("등기부 분석 실패 documentId=%s", document_id)
        await publish_run_error(key, exc)
    # TODO(#63): 분석이 끝나면(성공·실패 모두) 추출값을 지운다(설계서 2절 B7)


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
