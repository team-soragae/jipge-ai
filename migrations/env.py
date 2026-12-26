"""Alembic 마이그레이션 실행 환경.

- 접속 정보: app.core.config.Settings (.env의 DB_*)
- 대상: `jipge_ai` 스키마만. `jipge_back`(Spring Boot)과 `public`(PostGIS 시스템 테이블 등)은
  자동 생성 비교 대상에서 제외해,
  다른 스키마의 테이블을 삭제하는 마이그레이션이 만들어지지 않게 합니다.
- 확장(postgis, vector)은 jipge-infra 초기화 스크립트가 설치하므로 여기서 만들지 않습니다.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import get_settings
from app.db.base import DB_SCHEMA
from app.db.models import metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = metadata


def include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    """자동 생성 시 jipge_ai 스키마만 비교합니다."""
    if type_ == "schema":
        return name == DB_SCHEMA
    return True


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=target_metadata,
        include_schemas=True,
        include_name=include_name,
        version_table_schema=DB_SCHEMA,
        compare_type=True,
        **kwargs,
    )


def run_migrations_offline() -> None:
    """DB 연결 없이 SQL만 출력합니다. (uv run alembic upgrade head --sql)"""
    _configure(
        url=get_settings().database_url.render_as_string(hide_password=False),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        {"sqlalchemy.url": get_settings().database_url},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # 접속 계정의 기본 search_path는 jipge_ai가 먼저라서, 그대로 두면 autogenerate가
        # jipge_ai 테이블을 스키마 없는 이름으로 읽어 기존 테이블을 못 찾습니다.
        # 마이그레이션 동안만 public으로 두고, jipge_ai는 항상 스키마 이름을 붙여 다룹니다.
        connect_args={"server_settings": {"search_path": "public"}},
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
