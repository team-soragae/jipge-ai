"""공고문 적재 배치 테스트. PDF·DB·임베딩 API 없이 설정과 순수 함수만 확인한다. (ai #53, REQ-035)"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from app.domains.policy.batch.ingest_notices import (
    NOTICES,
    NoticeChunk,
    apply_status,
    find_pdf,
)
from app.domains.policy.models import NoticeProvider
from app.domains.policy.schemas import ApplicationStatus, PolicyId

SEOUL = NOTICES[0]


def test_p0_notices_are_seoul_and_molit_youth_rent() -> None:
    assert {n.policy_id for n in NOTICES} == {
        PolicyId.SEOUL_YOUTH_MONTHLY_RENT,
        PolicyId.MOLIT_YOUTH_MONTHLY_RENT,
    }


@pytest.mark.parametrize("spec", NOTICES, ids=lambda s: s.notice_id)
def test_notice_spec_fits_table_columns(spec) -> None:
    assert len(spec.notice_id) <= 50
    assert len(spec.title) <= 200
    assert spec.provider in {p.value for p in NoticeProvider}
    assert spec.url.startswith("https://")
    assert spec.sources
    for src in spec.sources:
        assert len(src.source_title) <= 200
        assert 1 <= src.first_page <= src.last_page
        assert src.filename.endswith(".pdf")


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 5, 5), ApplicationStatus.UPCOMING),
        (date(2026, 5, 6), ApplicationStatus.OPEN),
        (date(2026, 5, 19), ApplicationStatus.OPEN),
        (date(2026, 5, 20), ApplicationStatus.CLOSED),
    ],
)
def test_apply_status_by_period(today: date, expected: ApplicationStatus) -> None:
    assert apply_status(SEOUL, today) == expected


def test_apply_status_without_period_is_always_open() -> None:
    spec = replace(SEOUL, apply_start=None, apply_end=None)
    assert apply_status(spec, date(2026, 12, 26)) == ApplicationStatus.ALWAYS_OPEN


def test_notice_chunk_embedding_text_has_source_and_clause() -> None:
    chunk = NoticeChunk("N1", "모집 공고", 3, "2. 신청 자격", "본문")
    assert chunk.embedding_text == "모집 공고 | 2. 신청 자격\n본문"


def test_find_pdf_searches_subfolders(tmp_path: Path) -> None:
    target = tmp_path / "서울시" / "공고.pdf"
    target.parent.mkdir()
    target.write_bytes(b"%PDF-1.4")
    assert find_pdf(tmp_path, "공고.pdf") == target


def test_find_pdf_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        find_pdf(tmp_path, "없는파일.pdf")


# ---------------------------------------------------------------------------
# DB (jipge-infra DB 실행 후 uv run pytest -m db). 임베딩은 가짜 벡터를 쓴다
# ---------------------------------------------------------------------------
TEST_NOTICE_ID = "test_ingest_notice"


def _vec(axis: int) -> list[float]:
    from app.domains.policy.models import EMBEDDING_DIM

    v = [0.0] * EMBEDDING_DIM
    v[axis] = 1.0
    return v


@pytest.fixture
async def clean_test_notice():
    """save()는 커밋하므로 테스트 전후로 테스트 공고를 지운다."""
    from sqlalchemy import delete

    from app.db.session import dispose_engine, get_sessionmaker
    from app.domains.policy.models import PolicyNotice

    async def wipe() -> None:
        async with get_sessionmaker()() as s, s.begin():
            await s.execute(delete(PolicyNotice).where(PolicyNotice.notice_id == TEST_NOTICE_ID))

    await wipe()
    yield
    await wipe()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_db_save_replaces_chunks_on_rerun(clean_test_notice) -> None:
    from sqlalchemy import select

    from app.db.session import get_sessionmaker
    from app.domains.policy.batch.ingest_notices import save
    from app.domains.policy.models import EMBEDDING_MODEL, PolicyNotice, PolicyNoticeChunk

    spec = replace(SEOUL, notice_id=TEST_NOTICE_ID)
    first = [NoticeChunk(TEST_NOTICE_ID, "공고", p, "1. 개요", f"본문{p}") for p in (1, 2)]
    await save(spec, first, [_vec(0), _vec(1)], EMBEDDING_MODEL, date(2026, 12, 26))
    second = [NoticeChunk(TEST_NOTICE_ID, "공고", 3, None, "새 본문")]
    await save(
        replace(spec, title="바뀐 제목"), second, [_vec(2)], EMBEDDING_MODEL, date(2026, 12, 26)
    )

    async with get_sessionmaker()() as s:
        notice = await s.get(PolicyNotice, TEST_NOTICE_ID)
        rows = (
            await s.scalars(
                select(PolicyNoticeChunk).where(PolicyNoticeChunk.notice_id == TEST_NOTICE_ID)
            )
        ).all()
    assert notice is not None
    assert notice.title == "바뀐 제목"
    assert notice.apply_status == ApplicationStatus.CLOSED
    assert notice.notice_year == 2026
    assert [(r.page, r.clause, r.content) for r in rows] == [(3, None, "새 본문")]
    assert rows[0].embedding_model == EMBEDDING_MODEL
