"""턴·실행 이벤트 Stream 공통 함수. (Part: 에이전트 / 담당: 소민)

채팅 턴(turn:{turnId}:events)과 탭 실행(run:{runId}:events)이 같이 쓴다.
"""

import json
from typing import Any

from app.clients.valkey import get_valkey

EVENTS_TTL_SECONDS = 600  # 재연결 대비 보관 10분 (인터페이스 명세 4.4)


async def publish_event(key: str, event: str, data: dict[str, Any]) -> None:
    """이벤트 하나를 Stream에 넣는다."""
    await get_valkey().xadd(key, {"event": event, "data": json.dumps(data, ensure_ascii=False)})
