"""비동기 DB 엔진과 세션.

엔진은 처음 사용할 때 생성합니다. DB를 쓰지 않는 기능은 DB 없이도 실행·테스트할 수 있습니다.

사용 예시 (도메인 router)
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.db.session import get_session

    @router.get("/items")
    async def list_items(session: AsyncSession = Depends(get_session)): ...

도메인 service는 세션을 인자로 받습니다. (`async def fn(session, req)` 형태로 테스트에서 주입 가능)
"""

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        echo=settings.db_echo,
        pool_pre_ping=True,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 의존성. 요청 단위로 세션을 열고 닫습니다.

    commit은 호출하는 쪽에서 명시적으로 합니다.
    """
    async with get_sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    """애플리케이션 종료 시 커넥션 풀을 정리합니다.

    엔진이 생성되지 않았으면 아무것도 하지 않습니다.
    """
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()
