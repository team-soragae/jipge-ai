"""턴·실행 이벤트 Stream 공통 함수. (Part: 에이전트 / 담당: 소민)

채팅 턴(turn:{turnId}:events)과 탭 실행(run:{runId}:events)이 같이 쓴다.
"""

import asyncio
import json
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
    """Stream 이벤트를 끝 이벤트(done·error)까지 읽는다. 재연결이면 그 다음부터."""
    last_id = last_event_id or "0"
    valkey = get_valkey()

    while True:
        result = await valkey.xread({key: last_id}, block=XREAD_BLOCK_MS)
        if not result:
            continue

        _, entries = result[0]
        for entry_id, fields in entries:
            yield ServerSentEvent(id=entry_id, event=fields["event"], raw_data=fields["data"])
            last_id = entry_id
            if fields["event"] in END_EVENTS:
                return
