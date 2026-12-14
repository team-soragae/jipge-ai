"""DB 없이 실행되는 모델·마이그레이션 구조 검사."""

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.base import DB_SCHEMA
from app.db.models import metadata


def test_all_tables_use_jipge_ai_schema() -> None:
    """모든 모델은 jipge_ai 스키마에만 생성되어야 합니다."""
    for table in metadata.tables.values():
        assert table.schema == DB_SCHEMA, f"{table.name}: schema={table.schema}"


def test_migrations_have_single_head() -> None:
    """두 사람이 동시에 마이그레이션을 만들어 이력이 갈라지면 실패합니다.

    실패 시: dev를 반영한 뒤 자신의 마이그레이션 down_revision을 최신 head로 수정하세요.
    """
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()

    assert len(heads) == 1, f"Alembic head가 여러 개입니다: {heads}"
