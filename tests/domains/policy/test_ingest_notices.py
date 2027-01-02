"""공고문 적재 배치 테스트. PDF·DB·임베딩 API 없이 설정과 순수 함수를 확인한다. (ai #52·#53)"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from app.domains.policy.batch.ingest_notices import (
    NOTICES,
    NoticeChunk,
    apply_status,
    build_plan,
    chunk_rows,
)
from app.domains.policy.batch.sources import GUIDE_PREFIX, GUIDE_TITLE_PREFIXES, SourceKind
from app.domains.policy.models import NoticeProvider
from app.domains.policy.schemas import ApplicationStatus, PolicyId

SEOUL = NOTICES[0]


def test_judged_policies_have_notices() -> None:
    """판정 규칙이 있는 정책의 공고가 목록에 있다(나머지 공고·안내는 policy_id 없음도 가능)."""
    assert {n.policy_id for n in NOTICES} >= {
        PolicyId.SEOUL_YOUTH_MONTHLY_RENT,
        PolicyId.MOLIT_YOUTH_MONTHLY_RENT,
        PolicyId.SH_YOUTH_PURCHASE_RENTAL,
    }


def test_guides_have_no_apply_period_and_prefixed_id() -> None:
    guides = [n for n in NOTICES if n.kind is SourceKind.GUIDE]
    assert guides
    for g in guides:
        assert g.notice_id.startswith(GUIDE_PREFIX)
        assert g.apply_start is None and g.apply_end is None
        prefix = GUIDE_TITLE_PREFIXES[g.provider]
        assert all(s.source_title.startswith(prefix) for s in g.sources)


def test_notices_have_apply_period() -> None:
    """공고는 접수기간이 있어야 이용 가능한 공고를 고를 수 있다 (REQ-028)."""
    for n in NOTICES:
        if n.kind is SourceKind.NOTICE:
            assert n.apply_start is not None and n.apply_end is not None, n.notice_id
            assert n.notice_date <= n.apply_end


@pytest.mark.parametrize("spec", NOTICES, ids=lambda s: s.notice_id)
def test_notice_spec_fits_table_columns(spec) -> None:
    assert len(spec.notice_id) <= 50
    assert len(spec.title) <= 200
    assert spec.provider in {p.value for p in NoticeProvider}
    assert spec.url.startswith("https://")
    assert spec.sources
    for src in spec.sources:
        assert len(src.source_title) <= 200
        if src.first_page is not None:
            assert 1 <= src.first_page <= (src.last_page or src.first_page)
        assert src.file.endswith((".pdf", ".md", ".hwpx"))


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


def test_build_plan_skips_notice_without_file(tmp_path: Path) -> None:
    (tmp_path / "youth_safe_housing.md").write_text("# 제목\n## 입주대상\n" + "가" * 100, "utf-8")
    specs = tuple(
        n for n in NOTICES if n.notice_id in ("GUIDE_YOUTH_SAFE_HOUSING", SEOUL.notice_id)
    )
    plan, missing = build_plan(specs, [tmp_path])
    assert [s.notice_id for s, _ in plan] == ["GUIDE_YOUTH_SAFE_HOUSING"]
    assert len(missing) == 1 and missing[0].startswith(SEOUL.notice_id)
    chunk = plan[0][1][0]
    assert chunk.page is None
    assert chunk.source_title == "[포털 안내] 청년안심주택"


def test_chunk_rows_compare_content_for_skip() -> None:
    a = [NoticeChunk("N1", "공고", 1, "1. 개요", "본문")]
    b = [NoticeChunk("N1", "공고", 1, "1. 개요", "바뀐 본문")]
    assert chunk_rows(a) == chunk_rows(list(a))
    assert chunk_rows(a) != chunk_rows(b)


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


class RecordingEmbedder:
    """임베딩한 글을 기록하는 가짜. 실제 API를 부르지 않는다."""

    from app.domains.policy.embedding import EmbeddingProvider

    provider = EmbeddingProvider.GEMINI
    model = "gemini-embedding-001"

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def embed(self, texts, *, kind):  # noqa: ANN001
        from app.domains.policy.embedding import EmbeddingResult

        self.sent += texts
        return EmbeddingResult([[float(len(x))] for x in texts], 10 * len(texts), 0.15)


@pytest.mark.anyio
async def test_embed_and_save_reuses_stored_vectors_for_same_text() -> None:
    """청크 규칙을 바꿔도 글이 같은 청크는 DB 벡터를 쓰고, 바뀐 청크만 임베딩한다(chunk-v2)."""
    from app.domains.policy.batch.ingest_notices import embed_and_save

    same = NoticeChunk(SEOUL.notice_id, "공고문", 1, "자격", "그대로인 문단")
    changed = NoticeChunk(SEOUL.notice_id, "공고문", 2, "자격", "○ 입주자 띄어쓰기를 고친 문단")
    embedder = RecordingEmbedder()

    total = await embed_and_save(
        [(SEOUL, [same, changed])],
        embedder,
        to_db=False,
        to_cache=False,
        reuse={same.embedding_text: [0.5]},
    )

    assert embedder.sent == [changed.embedding_text]
    assert total == 10
