"""공고·공고문 청크 테이블 테스트. (ai #53, 테이블 정의서 v2.1 18·19절, REQ-035)

- 표시가 없는 테스트: DB 없이 모델 정의만 본다.
- `db` 표시 테스트: 실행 중인 PostgreSQL이 필요하다(uv run pytest -m db).
  사전 조건: jipge-infra `docker compose up -d db`, DB_PASSWORD 설정, `uv run alembic upgrade head`.
  각 테스트는 트랜잭션 안에서 실행하고 끝나면 되돌려 DB에 데이터를 남기지 않는다.
입력은 모두 합성 값이다.
"""

from datetime import date

import pytest
from sqlalchemy import CheckConstraint, delete, func, select
from sqlalchemy.exc import IntegrityError

from app.db.session import dispose_engine, get_engine
from app.domains.policy.models import (
    EMBEDDING_DIM,
    NoticeProvider,
    PolicyNotice,
    PolicyNoticeChunk,
)
from app.domains.policy.schemas import ApplicationStatus


def _checks(table) -> dict[str, str]:
    return {c.name: str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)}


def test_embedding_dimension_is_1536() -> None:
    assert EMBEDDING_DIM == 1536
    assert PolicyNoticeChunk.__table__.c.embedding.type.dim == 1536


def test_check_constraints_match_enums() -> None:
    checks = _checks(PolicyNotice.__table__)

    for value in NoticeProvider:
        assert f"'{value.value}'" in checks["ck_policy_notices_provider"]
    for value in ApplicationStatus:
        assert f"'{value.value}'" in checks["ck_policy_notices_apply_status"]


def test_chunk_belongs_to_notice_and_cascades() -> None:
    (fk,) = PolicyNoticeChunk.__table__.c.notice_id.foreign_keys

    assert fk.column.table is PolicyNotice.__table__
    assert fk.ondelete == "CASCADE"
    assert PolicyNoticeChunk.__table__.c.notice_id.nullable is False


def test_embedding_has_hnsw_cosine_index() -> None:
    (index,) = [i for i in PolicyNoticeChunk.__table__.indexes if "embedding" in i.columns]

    assert index.dialect_options["postgresql"]["using"] == "hnsw"
    assert index.dialect_options["postgresql"]["ops"] == {"embedding": "vector_cosine_ops"}


# ---------------------------------------------------------------------------
# 실제 DB
# ---------------------------------------------------------------------------


def _notice(notice_id: str = "test_notice_1") -> PolicyNotice:
    return PolicyNotice(
        notice_id=notice_id,
        policy_id="SEOUL_YOUTH_MONTHLY_RENT",
        provider="SEOUL",
        title="테스트용 합성 공고",
        notice_date=date(2026, 1, 1),
        notice_year=2026,
        apply_status="CLOSED",
        url="https://example.com/notice",
    )


def _unit(axis: int) -> list[float]:
    """axis 번째만 1인 단위 벡터."""
    vec = [0.0] * EMBEDDING_DIM
    vec[axis] = 1.0
    return vec


def _chunk(notice_id: str, content: str, embedding: list[float], page: int) -> PolicyNoticeChunk:
    return PolicyNoticeChunk(
        notice_id=notice_id,
        source_title="테스트용 합성 공고",
        page=page,
        content=content,
        embedding=embedding,
        embedding_model="test",
    )


@pytest.fixture
async def session():
    """트랜잭션을 열고 테스트가 끝나면 되돌린다."""
    from sqlalchemy.ext.asyncio import AsyncSession

    async with get_engine().connect() as conn:
        trans = await conn.begin()
        async with AsyncSession(bind=conn, expire_on_commit=False) as s:
            yield s
        if trans.is_active:  # 오류 테스트는 이미 되돌려진 상태
            await trans.rollback()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_db_stores_notice_with_defaults(session) -> None:
    session.add(_notice())
    await session.flush()

    row = await session.get(PolicyNotice, "test_notice_1")
    await session.refresh(row)

    assert row.required_docs == []
    assert row.collected_at is not None


@pytest.mark.db
@pytest.mark.anyio
async def test_db_rejects_unknown_apply_status(session) -> None:
    notice = _notice()
    notice.apply_status = "ALWAYS"  # 테이블 정의서 v2.1에서 ALWAYS_OPEN으로 바뀐 값
    session.add(notice)

    with pytest.raises(IntegrityError):
        await session.flush()


@pytest.mark.db
@pytest.mark.anyio
async def test_db_cosine_search_returns_nearest_chunk(session) -> None:
    session.add(_notice())
    await session.flush()
    session.add_all(
        [
            _chunk("test_notice_1", "소득 기준", _unit(0), page=3),
            _chunk("test_notice_1", "신청 방법", _unit(1), page=7),
        ]
    )
    await session.flush()

    query = _unit(1)
    nearest = await session.scalar(
        select(PolicyNoticeChunk)
        .order_by(PolicyNoticeChunk.embedding.cosine_distance(query))
        .limit(1)
    )

    assert nearest.content == "신청 방법"
    assert nearest.page == 7


@pytest.mark.db
@pytest.mark.anyio
async def test_db_deleting_notice_deletes_chunks(session) -> None:
    session.add(_notice())
    await session.flush()
    session.add(_chunk("test_notice_1", "본문", _unit(0), page=1))
    await session.flush()

    await session.execute(delete(PolicyNotice).where(PolicyNotice.notice_id == "test_notice_1"))
    left = await session.scalar(
        select(func.count())
        .select_from(PolicyNoticeChunk)
        .where(PolicyNoticeChunk.notice_id == "test_notice_1")
    )

    assert left == 0


@pytest.mark.db
@pytest.mark.anyio
async def test_db_rejects_wrong_dimension(session) -> None:
    session.add(_notice())
    await session.flush()
    session.add(_chunk("test_notice_1", "본문", [1.0, 0.0, 0.0], page=1))

    with pytest.raises(Exception, match="1536"):
        await session.flush()
