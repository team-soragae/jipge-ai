"""등기부 문서 임시 저장소(Valkey). (ai #61, 담당: 화영)

문서 상태·입력값·추출값을 Valkey에 JSON으로 1시간 저장한다(D-19).
만료 시간(TTL)이 지나면 Valkey가 키를 지우므로 따로 정리하는 작업이 필요 없다.
원본 파일은 여기에 저장하지 않는다. 메모리에서 추출하고 끝나면 버린다(upload.read_upload 참고).

문서 상태 (설계서 2.1절)
    EXTRACTING → REVIEW → ANALYZING → ANALYZED
    추출·분석 실패는 FAILED, 사용자 취소는 CANCELLED
    ANALYZED·FAILED·CANCELLED가 되면 추출값을 지우고 상태만 남긴다(만료까지)

없는 문서와 만료된 문서 구분
    키가 없으면 documentId(doc_ + ULID)에 든 생성 시각을 본다.
    1시간이 지났으면 410 DOCUMENT_EXPIRED, 아니면 404. 다른 회원의 문서도 404로 답한다.

값은 암호화해서 넣는다(crypto.py). Valkey AOF에 남아도 읽을 수 없게 하기 위해서다.
복호화가 안 되면(키가 바뀜) 만료와 같이 410으로 답해 다시 올리게 한다.

Valkey 연결(Redis)은 함수 인자로 받는다. 진입점(라우터)이 get_valkey()로 꺼내 넘긴다
(AGENTS.md 3절 Valkey 규칙). 키는 용도 접두사 contract:document:로 시작한다.

키를 고칠 때는 "있을 때만, 남은 만료 시간은 그대로"(xx·keepttl)로 쓴다.
취소·만료로 키가 지워진 뒤에 늦게 끝난 추출이 키를 다시 만들지 않게 하기 위해서다.

읽고 고쳐 쓰는 일(확인·수정, 분석 시작, 취소)은 update()로 한다. 읽은 뒤 다른 요청이 먼저 고쳤으면
다시 읽고 처음부터 한다. 버튼을 두 번 눌러 분석이 두 번 돌거나, 취소한 추출값이 되살아나지 않는다.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import status
from redis.asyncio import Redis
from redis.exceptions import WatchError
from ulid import ULID

from app.core.exceptions import JipgeError, NotFoundError
from app.domains.contract.document.crypto import UndecryptableError, decrypt, encrypt

DOCUMENT_TTL = timedelta(hours=1)  # 원본·추출값 보관 1시간 (D-19)
DOCUMENT_KEY = "contract:document:{document_id}"
DOCUMENT_ID_PREFIX = "doc_"
UPDATE_ATTEMPTS = 5  # 다른 요청과 겹쳤을 때 다시 해 보는 횟수

STATUS_EXTRACTING = "EXTRACTING"  # 업로드 완료, 추출 중
STATUS_REVIEW = "REVIEW"  # 추출 완료, 사용자 확인·수정 대기
STATUS_ANALYZING = "ANALYZING"  # 분석 진행 중
STATUS_ANALYZED = "ANALYZED"  # 분석 완료. 추출값 삭제됨
STATUS_FAILED = "FAILED"  # 추출·분석 실패. 추출값 삭제됨
STATUS_CANCELLED = "CANCELLED"  # 사용자 취소. 추출값 삭제됨

# 실패 이유 (설계서 2.1절)
FAILURE_NOT_REGISTRY = "NOT_REGISTRY_DOCUMENT"
FAILURE_OCR = "OCR_FAILED"
FAILURE_ANALYSIS = "RISK_ANALYSIS_FAILED"


class DocumentNotFoundError(NotFoundError):
    message = "서류를 찾을 수 없습니다."


class DocumentExpiredError(JipgeError):
    status_code = status.HTTP_410_GONE
    code = "DOCUMENT_EXPIRED"
    message = "업로드한 지 1시간이 지나 서류를 삭제했어요. 다시 올려주세요."


def _key(document_id: str) -> str:
    return DOCUMENT_KEY.format(document_id=document_id)


def new_document_id() -> str:
    return f"{DOCUMENT_ID_PREFIX}{ULID()}"


def _created_at(document_id: str) -> datetime | None:
    """documentId의 ULID에서 생성 시각을 꺼낸다. 형식이 틀리면 None."""
    if not document_id.startswith(DOCUMENT_ID_PREFIX):
        return None
    try:
        # 접두사를 제거하고 문자열을 ULID 객체로 뱐환하여 생성 시각 추출
        return ULID.from_str(document_id.removeprefix(DOCUMENT_ID_PREFIX)).datetime
    except ValueError:
        return None


async def create(
    valkey: Redis, document_id: str, owner_id: str, upload_input: dict[str, Any]
) -> str:
    """업로드를 추적하려고 업로드 한 건의 기록을 만든다.

    추출 중(EXTRACTING) 상태로 저장하고, 만료 시각(ISO 8601)을 돌려준다. (초기값)
    """
    expires_at = (datetime.now(UTC) + DOCUMENT_TTL).isoformat(timespec="seconds")
    document = {
        "documentId": document_id,
        "ownerId": owner_id,
        "status": STATUS_EXTRACTING,
        "expiresAt": expires_at,
        "input": upload_input,  # 주소·보증금·주소 코드·동·호
        "fields": [],
        "warnings": [],
        "failureCode": None,
    }
    ttl = int(DOCUMENT_TTL.total_seconds())
    await valkey.set(_key(document_id), _dump(document), ex=ttl)
    return expires_at


def _dump(document: dict[str, Any]) -> str:
    """파이썬 문서 객체를 JSON으로 바꾸고 암호화한다."""
    return encrypt(json.dumps(document, ensure_ascii=False))


async def load(valkey: Redis, document_id: str, owner_id: str) -> dict[str, Any]:
    """본인 문서를 읽는다. 없거나 다른 회원 것이면 404, 만료됐으면 410."""
    raw = await valkey.get(_key(document_id))
    if raw is None:
        created_at = _created_at(document_id)
        if created_at is not None and datetime.now(UTC) - created_at >= DOCUMENT_TTL:
            raise DocumentExpiredError()
        raise DocumentNotFoundError()
    try:
        # raw 데이터를 복호화한 후, 복호화된 JSON 문자열을 파이썬 객체로 변환
        document = json.loads(decrypt(raw))
    except UndecryptableError:
        # 키가 바뀌었거나 값이 손상됨. 다시 올리게 한다(값은 1시간 뒤 TTL로 지워진다)
        raise DocumentExpiredError() from None
    # 다른 회원의 문서인지 알려 주지 않으려고 없는 문서와 같은 404로 답한다
    if document.get("ownerId") != owner_id:
        raise DocumentNotFoundError()
    return document


async def save(valkey: Redis, document: dict[str, Any]) -> bool:
    """문서를 고쳐 저장한다. 키가 이미 지워졌으면 다시 만들지 않고 False."""
    saved = await valkey.set(
        _key(document["documentId"]),
        _dump(document),
        xx=True,  # 있을 때만 (기존 키가 존재하면 수정, 존재하지 않으면 저장하지 않는다)
        keepttl=True,  # 기존 키에 설정되어 있던 남은 만료 시간 그대로
    )
    return bool(saved)


async def update(
    valkey: Redis, document_id: str, owner_id: str, change: Callable[[dict[str, Any]], None]
) -> dict[str, Any]:
    """문서를 읽어 change로 고치고 저장한다. 저장한 문서를 돌려준다.

    change는 받은 문서를 직접 고치는 함수이다.
    고칠 수 없는 상태면 예외를 내고, 그러면 저장하지 않는다.
    겹치면 다시 부르므로 change에서 다른 일(이벤트 보내기 등)을 하지 않는다.
    없거나 다른 회원 것이면 404, 만료됐으면 410.
    """
    key = _key(document_id)
    # 동시에 같은 문서를 수정하는 상황이 자주 발생하지 않을 것으로 가정
    # 따라서 비관적 락이 아닌 낙관적 락을 적용
    # WATCH를 이용한 낙관적 동시성 제어를 위해 트랜잭션 Pipeline을 생성
    # .pipeline(): Redis 명령을 모아서 실행할 Pipeline 객체를 생성
    async with valkey.pipeline(transaction=True) as pipe:
        # Redis에서 동시 수정 충돌이 발생했을 때 재시도
        for attempt in range(1, UPDATE_ATTEMPTS + 1):
            # 낙관적 락(다른 요청의 변경 감지, 락 획득X)
            # 특정 Redis Key 감시
            # 이후 해당 Key의 값이 다른 클라이언트에 의해 변경되면 execute가 WatchError를 낸다
            await pipe.watch(key)
            document = await load(pipe, document_id, owner_id)
            change(document)
            # 트랜잭션 시작
            pipe.multi()
            # 문서 저장 명령을 Pipeline 큐에 등록 (execute() 호출 시 실행)
            pipe.set(key, _dump(document), xx=True, keepttl=True)
            try:
                # 큐에 등록된 Redis 명령들을 등록 순서대로 실행(하나의 원자적인 트랜잭션으로 처리)
                (saved,) = await pipe.execute()
            except WatchError:
                if attempt == UPDATE_ATTEMPTS:
                    raise
                continue
            if not saved:
                raise DocumentExpiredError()  # 읽고 저장하는 사이에 만료됨
            return document
    raise AssertionError("도달하지 않는다")


def mark_closed(document: dict[str, Any], status_: str, failure_code: str | None = None) -> None:
    """입력값·추출값을 지우고 상태만 남긴다. 저장은 하지 않는다."""
    document.update(status=status_, input={}, fields=[], warnings=[], failureCode=failure_code)


async def close(
    valkey: Redis, document: dict[str, Any], status_: str, failure_code: str | None = None
) -> bool:
    """내용을 지운 서류를 저장하기

    분석 완료·실패: 입력값·추출값을 지우고 상태만 남긴다(D-19, REQ-045).
    """
    # 서류 복사본
    closed = dict(document)

    # 복사본을 비워서 저장한다. 부른 쪽의 document는 바뀌지 않는다
    mark_closed(closed, status_, failure_code)
    return await save(valkey, closed)
