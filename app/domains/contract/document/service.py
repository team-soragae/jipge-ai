"""등기부 서비스: 업로드·추출·조회·확인·취소·분석 흐름. (ai #61·#63, 담당: 화영 / 분석 뼈대: 소민)

라우터(router.py)는 HTTP만 맡고, 순서와 상태 변경은 여기서 한다.
저장·검사는 같은 폴더의 부품을 부른다.
- upload.py   파일 크기·형식 검사
- store.py    Valkey 임시 저장소(암호화, 1시간)
- extract.py  추출(글자가 든 PDF. 사진·스캔본 OCR은 아직 없음)
- fields.py   필수 항목·발급일 검사, 저장할 값 거르기, 사용자가 고친 값 반영
- ../risk/analysis.py  위험분석(건축물대장·시세·판정·보고서)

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
from app.domains.contract.document.registry_parser import NotRegistryDocumentError
from app.domains.contract.document.upload import read_upload
from app.domains.contract.risk import analysis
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
    run_id, key = await start_run("등기부를 읽고 있어요", f"MEMBER:{owner_id}")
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

    실패하면 이유와 함께 FAILED로 남긴다(등기부 아님 NOT_REGISTRY_DOCUMENT, 판독 실패 OCR_FAILED).
    화면은 done을 받으면 GET으로 상태를 읽는다.
    원본(content)은 메모리에만 있고 이 함수가 끝나면 버려진다.
    [확인] 추출 실행의 done data 형식은 명세에 없다. 프론트 목업과 같이 빈 객체를 보낸다.
    """
    try:
        failure_code = None
        fields, warnings = [], []
        try:
            extracted = await extract_fields(content, file_type)
            # 정해진 항목만 남긴다(판독 원문 등은 저장하지 않음)
            fields, warnings = keep_known_fields(extracted.fields), extracted.warnings
        except NotRegistryDocumentError:
            logger.info("등기부가 아닌 문서 documentId=%s", document_id)
            failure_code = store.FAILURE_NOT_REGISTRY
        except Exception as exc:
            # 오류 메시지에 판독한 글자가 섞일 수 있어 예외 종류만 남긴다(NFR-017)
            logger.error("등기부 추출 실패 documentId=%s error=%s", document_id, type(exc).__name__)
            failure_code = store.FAILURE_OCR

        # 추출이 끝난 뒤에 읽는다. 추출(OCR)은 오래 걸려서 그 사이 취소됐을 수 있다
        # 이 시점에 저장된 상태는 아직 EXTRACTING이다(추출은 끝났지만 결과는 아래에서 저장)
        # EXTRACTING이면 그 사이 아무도 상태를 바꾸지 않은 것이라 결과를 저장하고,
        # 취소 등으로 바뀌었으면 덮어쓰지 않는다(취소하면 추출값을 지우기로 했다, REQ-045)
        def save_result(document: dict[str, Any]) -> None:
            if document["status"] != store.STATUS_EXTRACTING:
                raise DocumentNotEditableError()
            if failure_code:
                document["status"] = store.STATUS_FAILED
                document["failureCode"] = failure_code
            else:
                document["fields"] = fields
                document["warnings"] = warnings
                document["status"] = store.STATUS_REVIEW

        await store.update(valkey, document_id, owner_id, save_result)
    except JipgeError:
        # 추출 도중 취소되거나 만료된 문서. 저장하지 않고 이벤트만 끝낸다
        logger.info("추출 중 취소·만료된 문서 documentId=%s", document_id)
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
    # 수정 요청 데이터를 딕셔너리로 변환
    updates = {
        item["key"]: item["value"] for item in body.model_dump(mode="json", by_alias=True)["fields"]
    }

    def apply(document: dict[str, Any]) -> None:
        # 수정 가능한 상태가 아닌 경우
        if document["status"] != store.STATUS_REVIEW:
            raise DocumentNotEditableError()
        # 기존 데이터에 수정 내용 반영
        fields = apply_updates(document["fields"], updates)
        # 저장소에는 정해진 항목·키만 넣는다(추출값을 저장할 때와 같은 규칙)
        document["fields"] = keep_known_fields(fields)

    # valkey에서 기존 문서를 읽어 고치고 저장. 그 사이 만료되면 410
    document = await store.update(valkey, document_id, owner_id, apply)
    return UpdateFieldsResponse(
        missing_required=missing_required(document["fields"]),
        issued_date_warning=issued_date_warning(document["fields"], _today()),
    )


async def cancel_document(valkey: Redis, document_id: str, owner_id: str) -> None:
    """취소. 입력값·추출값을 즉시 지우고 CANCELLED 상태만 남긴다(REQ-045).

    분석 중(ANALYZING)에는 취소할 수 없다. 분석이 끝나면 어차피 추출값을 지운다.
    """

    def cancel(document: dict[str, Any]) -> None:
        if document["status"] == store.STATUS_ANALYZING:
            raise DocumentNotEditableError()
        store.mark_closed(document, store.STATUS_CANCELLED)

    await store.update(valkey, document_id, owner_id, cancel)


# ---------------------------------------------------------------------------
# 분석 진행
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
    # 서류를 꺼내서 본인 확인. 안 되는 서류면 Spring을 부르기 전에 끝낸다
    _check_analyzable(await store.load(valkey, document_id, owner_id))
    # 실행 토큰을 받는다. 결과를 저장할 때 subject와 같이 돌려줘야 한다(운영에서 없으면 403)
    accepted = await spring.accept_run(jwt)

    # 상태를 분석 중으로 바꾼다. 버튼을 두 번 눌러도 먼저 바꾼 쪽만 통과하고 나머지는 409다
    def start(document: dict[str, Any]) -> None:
        _check_analyzable(document)
        document["status"] = store.STATUS_ANALYZING

    document = await store.update(valkey, document_id, owner_id, start)
    try:
        run_id, key = await start_run("등기부를 분석하고 있어요", f"MEMBER:{owner_id}")
    except Exception:
        # 작업을 못 만들었으면 확인 단계로 되돌린다. 그대로 두면 다시 누를 수도 취소할 수도 없다
        document["status"] = store.STATUS_REVIEW
        await store.save(valkey, document)
        raise
    background_tasks.add_task(_run_analyze, valkey, key, document, body, accepted)
    return AnalyzeResponse(run_id=run_id)


def _check_analyzable(document: dict[str, Any]) -> None:
    """확인할 단계(REVIEW)이고 필수 항목이 다 있어야 분석할 수 있다."""
    if document["status"] != store.STATUS_REVIEW:
        raise DocumentNotEditableError()
    if missing := missing_required(document["fields"]):
        raise RequiredFieldsMissingError(detail={"missingRequired": missing})


async def _run_analyze(
    valkey: Redis,
    key: str,
    document: dict[str, Any],
    body: AnalyzeRequest,
    accepted: dict[str, Any],
) -> None:
    """응답 뒤에 실행한다. 위험분석 → Spring 저장(runs/complete) → 추출값 삭제 → done.

    runs.py _run_tool과 같은 흐름이다. 다른 점은 이력 목록용 riskAnalysis를 같이 보내는 것.
    accepted는 Spring 실행 접수 응답이다. subject와 runToken을 저장할 때 그대로 돌려준다.
    추출값은 성공해도 실패해도 지운다(설계서 2절 B7, REQ-045).
    """
    document_id = document["documentId"]
    try:
        analyzed = await analysis.analyze(document)
        # results[]와 riskAnalysis의 resultId가 같아야 한다. 다르면 Spring이 422
        result_id = f"res_{ULID()}"
        # 분석 결과를 저장해 달라고 Spring에 보내는 보고
        report = {
            # 분석을 시작한 회원
            "subject": accepted["subject"],
            # 분석을 시작한 대화 ID. Spring이 입력 카드가 이 대화의 것인지 확인한다(탭이면 None)
            "conversationId": body.conversation_id,
            # 보고서 전체(사용자가 보는 보고서는 이 안의 output)
            "results": [{"resultId": result_id, **analyzed.result}],
            # 이력 목록용 요약
            "riskAnalysis": {"resultId": result_id, **analyzed.risk_analysis},
        }
        # 대화에서 시작했으면 입력 카드가 있는 메시지에 결과 카드를 붙인다(설계서 9.4절)
        # 붙일 수 없으면 Spring이 카드만 빼고 보고서와 이력은 저장한다
        if body.input_component_id:
            # 결과 카드를 붙일 위치: "분석 진행"을 누른 입력 카드 ID
            report["inputComponentId"] = body.input_component_id
            # 붙일 결과 카드(카드 번호, 보고서 번호, 카드 내용)
            report["components"] = [
                {"componentId": f"cmp_{ULID()}", "resultId": result_id, **analyzed.card}
            ]
        completed = await spring.complete_run(report, accepted["runToken"])
        result_id = completed["resultIds"][0]
    except Exception as exc:
        # 예외 메시지에 주소·소유자가 섞일 수 있어 종류만 남긴다(설계서 11.1, NFR-017)
        # Spring이 거절한 이유는 오류 코드로 알 수 있다(토큰 없음 403, 형식 오류 422 등)
        logger.error(
            "등기부 분석 실패 documentId=%s error=%s code=%s",
            document_id,
            type(exc).__name__,
            getattr(exc, "code", None),
        )
        await _close(valkey, document, store.STATUS_FAILED, store.FAILURE_ANALYSIS)
        await publish_run_error(key, exc)
        return
    await _close(valkey, document, store.STATUS_ANALYZED)
    await publish_event(key, "done", {"resultId": result_id})


async def _close(
    valkey: Redis, document: dict[str, Any], status_: str, failure_code: str | None = None
) -> None:
    """추출값을 지우고 끝난 상태로 바꾼다. 지우지 못해도 이벤트는 보내야 해서 예외를 막는다.

    못 지운 값은 업로드 1시간 뒤 저장소가 지운다.
    """
    try:
        await store.close(valkey, document, status_, failure_code)
    except Exception as exc:
        logger.error(
            "추출값 삭제 실패 documentId=%s error=%s", document["documentId"], type(exc).__name__
        )
