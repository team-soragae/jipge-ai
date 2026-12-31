"""임베딩 비교용 로컬 벡터 파일. (ai #53, 담당: 용현)

DB(policy_notice_chunks)에는 운영 기준 모델 하나만 둔다(docs #67). 다른 모델과 비교할 때는
공급자마다 한 번만 임베딩해서 결과를 파일로 남기고, 평가는 파일을 읽어서 한다.
다시 적재하지 않아도 되므로 비교 비용이 공급자당 한 번만 든다.

위치: data/policy/embeddings/<CHUNK_VERSION>/<provider>.jsonl  (data/는 .gitignore 대상, 커밋 금지)
형식: 첫 줄은 {"meta": {...}}, 그 뒤로 청크 한 줄씩 {"key", "notice_id", ..., "embedding"}.
"""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.domains.policy.chunking import CHUNK_VERSION

CACHE_DIR = Path("data/policy/embeddings")


@dataclass(frozen=True)
class CacheMeta:
    provider: str
    model: str
    chunk_version: str
    chunk_count: int
    total_tokens: int | None  # API가 알려 준 토큰 합계. 측정 불가면 None
    cost_usd: float | None
    created_at: str  # ISO 8601 UTC
    source: str  # "api"(직접 임베딩) 또는 "db"(DB에서 꺼냄, 추가 비용 없음)


@dataclass(frozen=True)
class CachedChunk:
    key: str  # notice_id:순번. 같은 청크 버전이면 공급자가 달라도 같은 키
    notice_id: str
    source_title: str
    page: int
    clause: str | None
    content: str
    embedding: list[float]


def cache_path(provider: str, cache_dir: Path = CACHE_DIR) -> Path:
    return cache_dir / CHUNK_VERSION / f"{provider}.jsonl"


def chunk_key(notice_id: str, index: int) -> str:
    return f"{notice_id}:{index:04d}"


def write_cache(path: Path, meta: CacheMeta, rows: list[CachedChunk]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"meta": asdict(meta)}, ensure_ascii=False) + "\n")
        for row in rows:
            f.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")


def read_cache(path: Path) -> tuple[CacheMeta, list[CachedChunk]]:
    with path.open(encoding="utf-8") as f:
        meta = CacheMeta(**json.loads(f.readline())["meta"])
        rows = [CachedChunk(**json.loads(line)) for line in f if line.strip()]
    if len(rows) != meta.chunk_count:
        raise ValueError(f"{path}: 청크 수가 meta와 다르다 ({len(rows)} != {meta.chunk_count})")
    return meta, rows


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
