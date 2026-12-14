"""실행 중인 PostgreSQL이 필요한 테스트. (uv run pytest -m db)

사전 조건
- jipge-infra에서 `docker compose up -d`
- .env에 DB_PASSWORD 설정
- `uv run alembic upgrade head`
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.base import DB_SCHEMA
from app.db.session import dispose_engine, get_engine

pytestmark = pytest.mark.db


@pytest.fixture
async def engine_cleanup():
    """테스트마다 이벤트 루프가 달라지므로, 사용한 엔진을 테스트 종료 시 정리합니다."""
    yield
    await dispose_engine()


@pytest.mark.anyio
@pytest.mark.usefixtures("engine_cleanup")
async def test_connects_with_jipge_ai_schema() -> None:
    async with get_engine().connect() as conn:
        user = await conn.scalar(text("SELECT current_user"))
        schema = await conn.scalar(text("SELECT current_schema()"))

    assert user == "jipge_ai"
    assert schema == DB_SCHEMA


@pytest.mark.anyio
@pytest.mark.usefixtures("engine_cleanup")
async def test_migrations_are_applied() -> None:
    async with get_engine().connect() as conn:
        version = await conn.scalar(text(f"SELECT version_num FROM {DB_SCHEMA}.alembic_version"))

    assert version


def test_readiness_ok_when_db_available(client: TestClient) -> None:
    res = client.get("/health/ready")

    assert res.status_code == 200
    assert res.json() == {"status": "ok", "checks": {"db": "ok"}}
