"""임베딩 비교용 로컬 벡터 파일 테스트. (ai #53, REQ-035)"""

from pathlib import Path

import pytest

from app.domains.policy.batch.embedding_cache import (
    CachedChunk,
    CacheMeta,
    cache_path,
    chunk_key,
    read_cache,
    write_cache,
)
from app.domains.policy.batch.ingest_notices import NOTICES, NoticeChunk, cached_rows
from app.domains.policy.chunking import CHUNK_VERSION


def _meta(count: int) -> CacheMeta:
    return CacheMeta(
        provider="gemini",
        model="gemini-embedding-001",
        chunk_version=CHUNK_VERSION,
        chunk_count=count,
        total_tokens=10,
        cost_usd=0.0000002,
        created_at="2026-12-26T00:00:00+00:00",
        source="api",
    )


def _row(i: int) -> CachedChunk:
    return CachedChunk(chunk_key("N1", i), "N1", "공고", i + 1, "1. 개요", f"본문{i}", [0.1, 0.2])


def test_cache_path_is_split_by_chunk_version(tmp_path: Path) -> None:
    assert cache_path("gemini", tmp_path) == tmp_path / CHUNK_VERSION / "gemini.jsonl"


def test_chunk_key_is_zero_padded() -> None:
    assert chunk_key("N1", 7) == "N1:0007"


def test_write_and_read_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "v1" / "gemini.jsonl"
    rows = [_row(0), _row(1)]
    write_cache(path, _meta(2), rows)
    meta, got = read_cache(path)
    assert meta == _meta(2)
    assert got == rows


def test_read_rejects_count_mismatch(tmp_path: Path) -> None:
    path = tmp_path / "gemini.jsonl"
    write_cache(path, _meta(3), [_row(0)])
    with pytest.raises(ValueError, match="청크 수"):
        read_cache(path)


def test_cached_rows_numbers_chunks_per_notice() -> None:
    seoul, molit = NOTICES[0], NOTICES[1]
    plan = [
        (seoul, [NoticeChunk(seoul.notice_id, "a", 1, None, "x")] * 2),
        (molit, [NoticeChunk(molit.notice_id, "b", 23, None, "y")]),
    ]
    rows = cached_rows(plan, [[1.0], [2.0], [3.0]])
    assert [r.key for r in rows] == [
        f"{seoul.notice_id}:0000",
        f"{seoul.notice_id}:0001",
        f"{molit.notice_id}:0000",
    ]
    assert [r.embedding for r in rows] == [[1.0], [2.0], [3.0]]


def test_cached_rows_rejects_extra_vectors() -> None:
    seoul = NOTICES[0]
    plan = [(seoul, [NoticeChunk(seoul.notice_id, "a", 1, None, "x")])]
    with pytest.raises(ValueError, match="벡터 수"):
        cached_rows(plan, [[1.0], [2.0]])
