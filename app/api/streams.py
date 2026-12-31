"""턴·실행 이벤트 Stream 공통 함수. (Part: 에이전트 / 담당: 소민)

채팅 턴(turn:{turnId}:events)과 탭 실행(run:{runId}:events)이 같이 쓴다.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi.sse import ServerSentEvent
from redis.exceptions import RedisError

from app.clients.jwks import UpstreamUnavailableError
from app.clients.valkey import get_valkey

EVENTS_TTL_SECONDS = 600  # 재연결 대비 보관 10분 (인터페이스 명세 4.4)
XREAD_BLOCK_MS = 3000  # 새 이벤트를 기다리는 시간. 클라이언트 socket_timeout(5초)보다 짧아야 한다
OWNER_KEY = "{key}:owner"  # 이 이벤트를 만든 사용자. 구독할 때 본인인지 확인한다
OWNER_TTL_SECONDS = EVENTS_TTL_SECONDS + 60  # Stream보다 먼저 사라지지 않게 조금 더 둔다
# 재전송이 첫 요청보다 먼저 확인할 수 있어 잠깐 기다린다. 첫 status 3초 이내(명세 4.2)보다 짧게 둔다
EVENTS_WAIT_SECONDS = 1.0
EVENTS_CHECK_SECONDS = 0.1
# 시작하고 이 시간이 지나도 끝나지 않으면 연결을 닫는다(인터페이스 명세 5.1). Spring이 실행 중인
# 턴을 중단으로 보는 시간(running-turn-timeout)과 같다. 하나를 바꾸면 같이 바꾼다
EVENTS_MAX_SECONDS = 150
END_EVENTS = {"done", "error"}  # 이 이벤트를 보내면 스트림을 닫는다


async def publish_event(key: str, event: str, data: dict[str, Any]) -> None:
    """이벤트 하나를 Stream에 넣는다."""
    await get_valkey().xadd(key, {"event": event, "data": json.dumps(data, ensure_ascii=False)})


async def start_events(key: str, owner: str, status: dict[str, Any]) -> None:
    """Stream을 만든다. 만든 사용자를 먼저 저장하고 첫 status를 넣는다.

    사용자 저장이 실패하면 Stream도 만들지 않는다. 주인을 모르는 이벤트가 생기지 않게 한다.
    Valkey에 접속하지 못하면 503이다. 잠시 뒤 다시 하면 되는 장애라 500으로 두지 않는다.
    """
    valkey = get_valkey()
    try:
        await valkey.set(OWNER_KEY.format(key=key), owner, ex=OWNER_TTL_SECONDS)
        await publish_event(key, "status", status)
        await valkey.expire(key, EVENTS_TTL_SECONDS)
    except RedisError as exc:
        raise UpstreamUnavailableError() from exc


async def wait_for_events(key: str) -> bool:
    """Stream이 있는지 확인한다. 없으면 EVENTS_WAIT_SECONDS까지 기다리고, 그래도 없으면 False다.

    Valkey에 접속하지 못하면 503이다. 없는 것인지 알 수 없으므로 False로 돌려주지 않는다.
    """
    valkey = get_valkey()
    checks = round(EVENTS_WAIT_SECONDS / EVENTS_CHECK_SECONDS)
    try:
        for _ in range(checks):
            if await valkey.exists(key):
                return True
            await asyncio.sleep(EVENTS_CHECK_SECONDS)
        return bool(await valkey.exists(key))
    except RedisError as exc:
        raise UpstreamUnavailableError() from exc


async def read_events(key: str, last_event_id: str | None) -> AsyncIterator[ServerSentEvent]:
    """Stream 이벤트를 끝 이벤트(done·error)까지 읽는다. 재연결이면 그 다음부터.

    서버가 재시작되면 끝 이벤트가 영영 오지 않는다. 그때는 error를 보내고 닫는다.
    """
    last_id = last_event_id or "0"
    valkey = get_valkey()

    while True:
        result = await valkey.xread({key: last_id}, block=XREAD_BLOCK_MS)
        if not result:
            if await _is_abandoned(key):
                yield _abandoned_error(last_id)
                return
            continue

        _, entries = result[0]
        for entry_id, fields in entries:
            yield ServerSentEvent(id=entry_id, event=fields["event"], raw_data=fields["data"])
            last_id = entry_id
            if fields["event"] in END_EVENTS:
                return


async def _is_abandoned(key: str) -> bool:
    """끝 이벤트를 더 기다려도 소용없는지. Stream이 사라졌거나 시작한 지 너무 오래됐으면 True다.

    시작 시각은 첫 이벤트 ID(밀리초-순번)에서 읽는다. 구독한 때부터 세면 재연결할 때마다 늘어난다.
    """
    first = await get_valkey().xrange(key, count=1)
    if not first:
        return True
    started_ms = int(first[0][0].split("-")[0])
    return time.time() * 1000 - started_ms > EVENTS_MAX_SECONDS * 1000


def _abandoned_error(last_id: str) -> ServerSentEvent:
    """실행이 끊겼다고 알리는 error. 이 연결에만 보내고 Stream에는 넣지 않는다.

    마지막 ID의 다음 번호를 붙인다. ID가 없으면 브라우저가 앞 이벤트의 ID를 그대로 쓰고,
    화면은 이미 받은 이벤트로 보고 버린다(frontend useEventStream).
    """
    milliseconds, _, sequence = last_id.partition("-")
    error = {
        "code": "AI_FAILED",
        "detail": "답변을 가져오지 못했습니다. 잠시 후 다시 시도해주세요.",
        "retryable": True,
        "partial": False,
    }
    return ServerSentEvent(
        id=f"{milliseconds}-{int(sequence or 0) + 1}",
        event="error",
        raw_data=json.dumps(error, ensure_ascii=False),
    )
