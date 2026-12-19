"""Valkey 클라이언트. (Part: 에이전트 / 담당: 소민)

Valkey는 Redis와 통신 규약이 같아서 `redis.asyncio` 클라이언트로 접속한다.
SSE 이벤트(Streams)를 XADD로 넣고 XREAD로 읽을 때 쓴다.
"""

from functools import lru_cache

from redis.asyncio import Redis

from app.core.config import get_settings


@lru_cache
def get_valkey() -> Redis:
    """앱 전체가 함께 쓰는 클라이언트. 처음 부를 때 만들고 이후에는 같은 객체를 돌려준다.

    만들 때는 접속하지 않는다. 첫 명령을 보낼 때 접속하므로 Valkey가 꺼져 있어도 앱은 뜬다.
    """
    settings = get_settings()
    return Redis(
        host=settings.valkey_host,
        port=settings.valkey_port,
        password=settings.valkey_password.get_secret_value() if settings.valkey_password else None,
        decode_responses=True,  # bytes 대신 str로 받는다. 이벤트 JSON·Stream ID가 모두 텍스트
    )


async def close_valkey() -> None:
    """앱 종료 시 커넥션 풀을 닫는다. 클라이언트를 만든 적이 없으면 아무것도 하지 않는다."""
    if get_valkey.cache_info().currsize:
        await get_valkey().aclose()
        get_valkey.cache_clear()
