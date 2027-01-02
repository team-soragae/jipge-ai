"""공고문·안내 문서를 청크로 나눠 임베딩하고 DB에 넣는다. (ai #52·#53, 담당: 용현)

넣는 테이블: policy_notices, policy_notice_chunks

넣을 문서 목록은 sources.yaml에 있다(읽는 코드 sources.py). 문서를 추가할 때는 YAML만 고친다.
- 공고: SH·LH·서울시·국토부 모집 공고문(PDF). 원본은 레포에 넣지 않고 사람이 받아 둔다.
- 안내: 서울주거포털 정책 안내 페이지 본문(md). notice_id가 GUIDE_로 시작한다.

원본 폴더는 --source-dir로 준다(여러 번 줄 수 있다). 파일이 아직 없는 문서는 건너뛰고 알려 준다.

임베딩은 유료 호출이다(Gemini gemini-embedding-001, 단가는 embedding.PROVIDERS).
먼저 --dry-run으로 문서별 청크 수·예시와 예상 금액을 확인하고, 확인받은 뒤 실행한다.
DB에 이미 같은 청크가 있는 문서는 다시 임베딩하지 않는다(--force로 전부 다시).

실행 예:
    uv run python -m app.domains.policy.batch.ingest_notices \\
        --source-dir "<공고 PDF 폴더>" --source-dir data/policy/pages --dry-run
    uv run python -m app.domains.policy.batch.ingest_notices --source-dir ... --only GUIDE_

모델 비교(embedding_cache 참고):
    --store db      DB에만 저장 (기본)
    --store cache   DB는 그대로 두고 비교용 파일에만 저장
    --store both    DB와 파일 둘 다
    --export-db     DB에 이미 있는 벡터를 파일로 꺼낸다. API를 부르지 않아 비용 없음
"""

import argparse
import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from app.core.logging import setup_logging
from app.domains.policy.batch.embedding_cache import (
    CachedChunk,
    CacheMeta,
    cache_path,
    chunk_key,
    now_iso,
    write_cache,
)
from app.domains.policy.batch.sources import (
    NoticeSpec,
    SourceSpec,
    find_file,
    load_sources,
    read_source,
)
from app.domains.policy.chunking import CHUNK_VERSION, Chunk, chunk_pages
from app.domains.policy.embedding import (
    PROVIDERS,
    Embedder,
    embedding_input,
    make_embedder,
)
from app.domains.policy.schemas import ApplicationStatus

logger = logging.getLogger(__name__)

KRW_PER_USD = 1450  # 금액 보고용 대략 환율

NOTICES: tuple[NoticeSpec, ...] = load_sources()
SAMPLE_CHUNKS = 3  # --dry-run에서 문서마다 보여 줄 청크 예시 수


@dataclass(frozen=True)
class NoticeChunk:
    notice_id: str
    source_title: str
    page: int | None
    clause: str | None
    content: str

    @property
    def embedding_text(self) -> str:
        return embedding_input(self.source_title, self.clause, self.content)


def apply_status(spec: NoticeSpec, today: date) -> ApplicationStatus:
    """접수 기간과 오늘 날짜로 접수 상태를 정한다."""
    if spec.apply_start is None or spec.apply_end is None:
        return ApplicationStatus.ALWAYS_OPEN
    if today < spec.apply_start:
        return ApplicationStatus.UPCOMING
    if today > spec.apply_end:
        return ApplicationStatus.CLOSED
    return ApplicationStatus.OPEN


# ---------------------------------------------------------------------------
# 문서 → 청크
# ---------------------------------------------------------------------------
def source_chunks(spec: NoticeSpec, src: SourceSpec, source_dirs: list[Path]) -> list[NoticeChunk]:
    pages = read_source(find_file(source_dirs, src.file), src)
    chunks: list[Chunk] = chunk_pages(pages, src.headings, drop=src.drop)
    return [
        NoticeChunk(spec.notice_id, src.source_title, c.page, c.clause, c.content) for c in chunks
    ]


def build_chunks(spec: NoticeSpec, source_dirs: list[Path]) -> list[NoticeChunk]:
    out: list[NoticeChunk] = []
    for src in spec.sources:
        out += source_chunks(spec, src, source_dirs)
    return out


def build_plan(
    specs: tuple[NoticeSpec, ...], source_dirs: list[Path]
) -> tuple[list[tuple[NoticeSpec, list[NoticeChunk]]], list[str]]:
    """문서별 청크를 만든다. 원본 파일이 아직 없는 문서는 건너뛰고 (ID: 이유)로 돌려준다."""
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]] = []
    skipped: list[str] = []
    for spec in specs:
        try:
            plan.append((spec, build_chunks(spec, source_dirs)))
        except FileNotFoundError as e:
            skipped.append(f"{spec.notice_id}: {e}")
    return plan, skipped


def chunk_rows(chunks: list[NoticeChunk]) -> list[tuple[str, int | None, str | None, str]]:
    """DB와 비교할 청크 내용. 같으면 다시 임베딩하지 않는다."""
    return [(c.source_title, c.page, c.clause, c.content) for c in chunks]


def count_tokens(texts: list[str]) -> int:
    """임베딩 모델 토크나이저(cl100k_base)로 센 토큰 수. 예상 금액 계산용."""
    import tiktoken

    enc = tiktoken.get_encoding("cl100k_base")
    return sum(len(enc.encode(t)) for t in texts)


def cost_line(tokens: int | None, price_per_1m_usd: float) -> str:
    if tokens is None:
        return "토큰 수 측정 불가(API 응답에 사용량 없음). 제공사 사용량 화면에서 확인"
    usd = tokens * price_per_1m_usd / 1_000_000
    return f"{tokens:,} 토큰 → ${usd:.6f} (약 {usd * KRW_PER_USD:.2f}원)"


# ---------------------------------------------------------------------------
# DB 저장
# ---------------------------------------------------------------------------
async def save(
    spec: NoticeSpec,
    chunks: list[NoticeChunk] | None,
    vectors: list[list[float]],
    embedding_model: str,
    today: date,
) -> None:
    """공고 행을 넣거나 고치고 청크를 갈아 끼운다. chunks가 None이면 공고 행만 고친다."""
    from sqlalchemy import delete
    from sqlalchemy.dialects.postgresql import insert

    from app.db.session import get_sessionmaker
    from app.domains.policy.models import PolicyNotice, PolicyNoticeChunk

    row = {
        "notice_id": spec.notice_id,
        "policy_id": spec.policy_id,
        "provider": spec.provider,
        "title": spec.title,
        "district": spec.district,
        "notice_date": spec.notice_date,
        "notice_year": spec.notice_year,
        "apply_start": spec.apply_start,
        "apply_end": spec.apply_end,
        "apply_status": apply_status(spec, today).value,
        "url": spec.url,
    }
    stmt = insert(PolicyNotice).values(**row)
    stmt = stmt.on_conflict_do_update(index_elements=["notice_id"], set_=row)
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(stmt)
        if chunks is None:
            return
        await session.execute(
            delete(PolicyNoticeChunk).where(PolicyNoticeChunk.notice_id == spec.notice_id)
        )
        session.add_all(
            PolicyNoticeChunk(
                notice_id=c.notice_id,
                source_title=c.source_title,
                page=c.page,
                clause=c.clause,
                content=c.content,
                embedding=v,
                embedding_model=embedding_model,
            )
            for c, v in zip(chunks, vectors, strict=True)
        )


async def unchanged_notices(
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]], embedding_model: str
) -> set[str]:
    """DB에 같은 모델로 같은 청크가 이미 있는 문서 ID. 이 문서는 다시 임베딩하지 않는다."""
    from sqlalchemy import select

    from app.db.session import get_sessionmaker
    from app.domains.policy.models import PolicyNoticeChunk

    same: set[str] = set()
    async with get_sessionmaker()() as session:
        for spec, chunks in plan:
            rows = (
                await session.scalars(
                    select(PolicyNoticeChunk)
                    .where(PolicyNoticeChunk.notice_id == spec.notice_id)
                    .order_by(PolicyNoticeChunk.id)
                )
            ).all()
            got = [(r.source_title, r.page, r.clause, r.content) for r in rows]
            if (
                rows
                and got == chunk_rows(chunks)
                and {r.embedding_model for r in rows} == {embedding_model}
            ):
                same.add(spec.notice_id)
    return same


async def stored_vectors(
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]], embedding_model: str
) -> dict[str, list[float]]:
    """DB에 같은 모델로 이미 임베딩한 청크의 벡터. 키는 임베딩에 넣은 글(embedding_text).

    청크 규칙을 바꿔도 내용이 그대로인 청크가 많다.
    같은 글은 같은 벡터가 나오므로 다시 부르지 않는다.
    """
    from sqlalchemy import select

    from app.db.session import get_sessionmaker
    from app.domains.policy.models import PolicyNoticeChunk

    ids = [spec.notice_id for spec, _ in plan]
    if not ids:
        return {}
    async with get_sessionmaker()() as session:
        rows = (
            await session.scalars(
                select(PolicyNoticeChunk).where(
                    PolicyNoticeChunk.notice_id.in_(ids),
                    PolicyNoticeChunk.embedding_model == embedding_model,
                )
            )
        ).all()
    return {
        embedding_input(r.source_title, r.clause, r.content): [float(x) for x in r.embedding]
        for r in rows
    }


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def cached_rows(
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]], vectors: list[list[float]]
) -> list[CachedChunk]:
    """plan 순서대로 청크와 벡터를 묶는다. 키는 공고별 순번이다."""
    rows: list[CachedChunk] = []
    it = iter(vectors)
    for spec, chunks in plan:
        for idx, c in enumerate(chunks):
            rows.append(
                CachedChunk(
                    key=chunk_key(spec.notice_id, idx),
                    notice_id=c.notice_id,
                    source_title=c.source_title,
                    page=c.page,
                    clause=c.clause,
                    content=c.content,
                    embedding=next(it),
                )
            )
    if next(it, None) is not None:
        raise ValueError("벡터 수가 청크 수보다 많다")
    return rows


async def embed_and_save(
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]],
    embedder: Embedder,
    *,
    to_db: bool,
    to_cache: bool,
    skip: frozenset[str] = frozenset(),
    reuse: dict[str, list[float]] | None = None,
) -> int | None:
    """공고별로 임베딩하고 저장한다. 실제 토큰 합계를 돌려준다(측정 불가면 None).

    skip에 든 문서는 임베딩하지 않고 공고 행(제목·접수 상태 등)만 고친다. DB 저장일 때만 쓴다.
    reuse에 같은 글이 있는 청크는 그 벡터를 쓰고, 나머지 청크만 임베딩한다.
    """
    reuse = reuse or {}
    price = PROVIDERS[embedder.provider].price_per_1m_usd
    today = date.today()
    total: int | None = 0
    all_vectors: list[list[float]] = []
    for spec, chunks in plan:
        if spec.notice_id in skip:
            await save(spec, None, [], embedder.model, today)
            logger.info("%s: 청크가 DB와 같아 임베딩 건너뜀(공고 행만 갱신)", spec.notice_id)
            continue
        texts = [c.embedding_text for c in chunks]
        new_texts = list(dict.fromkeys(x for x in texts if x not in reuse))
        result = await embedder.embed(new_texts, kind="document") if new_texts else None
        fresh = dict(zip(new_texts, result.vectors, strict=True)) if result else {}
        vectors = [reuse.get(x) or fresh[x] for x in texts]
        if to_db:
            await save(spec, chunks, vectors, embedder.model, today)
        all_vectors += vectors
        used = 0 if result is None else result.total_tokens
        total = None if total is None or used is None else total + used
        logger.info(
            "%s: 청크 %d개 중 %d개 임베딩(%d개는 DB 벡터 재사용), 실제 사용량 %s",
            spec.notice_id,
            len(chunks),
            len(new_texts),
            len(texts) - len([x for x in texts if x not in reuse]),
            cost_line(used, price),
        )
    if to_cache:
        rows = cached_rows(plan, all_vectors)
        meta = CacheMeta(
            provider=str(embedder.provider),
            model=embedder.model,
            chunk_version=CHUNK_VERSION,
            chunk_count=len(rows),
            total_tokens=total,
            cost_usd=None if total is None else total * price / 1_000_000,
            created_at=now_iso(),
            source="api",
        )
        path = cache_path(str(embedder.provider))
        write_cache(path, meta, rows)
        logger.info("비교용 벡터 %d개를 %s에 저장", len(rows), path)
    return total


async def export_db_to_cache(plan: list[tuple[NoticeSpec, list[NoticeChunk]]]) -> Path:
    """DB의 벡터를 비교용 파일로 꺼낸다. 지금 청크 규칙으로 만든 청크와 같을 때만 쓴다."""
    from sqlalchemy import select

    from app.db.session import dispose_engine, get_sessionmaker
    from app.domains.policy.models import PolicyNoticeChunk

    vectors: list[list[float]] = []
    models: set[str] = set()
    try:
        async with get_sessionmaker()() as session:
            for spec, chunks in plan:
                rows = (
                    await session.scalars(
                        select(PolicyNoticeChunk)
                        .where(PolicyNoticeChunk.notice_id == spec.notice_id)
                        .order_by(PolicyNoticeChunk.id)
                    )
                ).all()
                got = [(r.page, r.clause, r.content) for r in rows]
                want = [(c.page, c.clause, c.content) for c in chunks]
                if got != want:
                    raise SystemExit(
                        f"{spec.notice_id}: DB 청크가 지금 청크 규칙({CHUNK_VERSION})과 다르다"
                    )
                vectors += [list(map(float, r.embedding)) for r in rows]
                models |= {r.embedding_model for r in rows}
    finally:
        await dispose_engine()
    if len(models) != 1:
        raise SystemExit(f"DB에 모델이 하나가 아니다: {sorted(models)}")
    model = models.pop()
    provider = next(str(p) for p, ps in PROVIDERS.items() if ps.model == model)
    rows = cached_rows(plan, vectors)
    meta = CacheMeta(
        provider=provider,
        model=model,
        chunk_version=CHUNK_VERSION,
        chunk_count=len(rows),
        total_tokens=None,  # 적재 때 비용은 작업 기록 참고
        cost_usd=0.0,
        created_at=now_iso(),
        source="db",
    )
    path = cache_path(provider)
    write_cache(path, meta, rows)
    return path


def log_plan(plan: list[tuple[NoticeSpec, list[NoticeChunk]]], samples: int) -> None:
    for spec, chunks in plan:
        sizes = [len(c.content) for c in chunks]
        logger.info(
            "%s: 청크 %d개, 글자 평균 %d·최대 %d, 조항 없음 %d개",
            spec.notice_id,
            len(chunks),
            sum(sizes) // max(len(sizes), 1),
            max(sizes, default=0),
            sum(c.clause is None for c in chunks),
        )
        step = max(len(chunks) // max(samples, 1), 1)
        for c in chunks[::step][:samples]:
            head = c.content.replace("\n", " / ")[:120]
            logger.info("    예시 [%s p.%s %s] %s", c.source_title, c.page, c.clause, head)


async def check_unchanged(
    plan: list[tuple[NoticeSpec, list[NoticeChunk]]], embedding_model: str
) -> tuple[set[str], dict[str, list[float]]]:
    """(그대로인 문서 ID, 다시 쓸 수 있는 청크 벡터)."""
    from app.db.session import dispose_engine

    try:
        same = await unchanged_notices(plan, embedding_model)
        todo = [(s, c) for s, c in plan if s.notice_id not in same]
        return same, await stored_vectors(todo, embedding_model)
    finally:
        await dispose_engine()


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source-dir",
        "--pdf-dir",
        dest="source_dirs",
        type=Path,
        action="append",
        required=True,
        help="원본 문서 폴더(여러 번 가능)",
    )
    parser.add_argument(
        "--only", nargs="*", help="이 접두사로 시작하는 notice_id만(예: GUIDE_ SH_)"
    )
    parser.add_argument("--dry-run", action="store_true", help="청크·예시·예상 금액만 보고 끝낸다")
    parser.add_argument("--samples", type=int, default=SAMPLE_CHUNKS, help="문서별 청크 예시 수")
    parser.add_argument("--force", action="store_true", help="DB와 같은 문서도 다시 임베딩한다")
    parser.add_argument("--dump", type=Path, help="청크를 JSONL로 저장(확인용, 커밋 금지)")
    parser.add_argument(
        "--store",
        choices=["db", "cache", "both"],
        default="db",
        help="저장 위치: DB(기본), 비교용 파일, 둘 다",
    )
    parser.add_argument(
        "--export-db", action="store_true", help="DB 벡터를 비교용 파일로 꺼낸다(API 호출 없음)"
    )
    args = parser.parse_args()

    specs = tuple(
        s for s in NOTICES if not args.only or any(s.notice_id.startswith(o) for o in args.only)
    )
    plan, missing = build_plan(specs, args.source_dirs)
    for line in missing:
        logger.warning("원본 파일이 없어 건너뜀 - %s", line)
    log_plan(plan, args.samples)

    if args.dump:
        with args.dump.open("w", encoding="utf-8") as f:
            for _, chunks in plan:
                for c in chunks:
                    f.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
        logger.info("청크를 %s에 저장", args.dump)

    if args.export_db:
        path = asyncio.run(export_db_to_cache(plan))
        logger.info("DB 벡터를 %s에 저장 (API 호출 없음)", path)
        return

    model = PROVIDERS[next(iter(PROVIDERS))].model
    skip: set[str] = set()
    reuse: dict[str, list[float]] = {}
    if args.store == "db" and not args.force:
        try:
            skip, reuse = asyncio.run(check_unchanged(plan, model))
        except Exception as e:  # DB가 없으면 전부 새로 넣는 것으로 본다
            logger.warning("DB와 비교하지 못해 전부 임베딩하는 것으로 계산한다: %s", e)
    todo = [(s, c) for s, c in plan if s.notice_id not in skip]
    if skip:
        logger.info("DB와 같아 임베딩하지 않을 문서 %d개: %s", len(skip), ", ".join(sorted(skip)))
    todo_texts = [c.embedding_text for _, chunks in todo for c in chunks]
    new_texts = list(dict.fromkeys(x for x in todo_texts if x not in reuse))
    if todo:
        logger.info(
            "바뀐 문서의 청크 %d개 중 %d개는 DB 벡터를 다시 쓰고 %d개만 임베딩한다",
            len(todo_texts),
            len(todo_texts) - len([x for x in todo_texts if x not in reuse]),
            len(new_texts),
        )
    tokens = count_tokens(new_texts)
    for provider, ps in PROVIDERS.items():
        # Gemini 토크나이저와 달라 cl100k 기준 근사값이다
        logger.info(
            "임베딩할 문서 %d개, 예상 사용량 %s(%s): %s",
            len(todo),
            provider,
            ps.model,
            cost_line(tokens, ps.price_per_1m_usd),
        )

    if args.dry_run:
        return
    embedder = make_embedder()
    total = asyncio.run(
        embed_and_save(
            plan,
            embedder,
            to_db=args.store in ("both", "db"),
            to_cache=args.store in ("both", "cache"),
            skip=frozenset(skip),
            reuse=reuse,
        )
    )
    price = PROVIDERS[embedder.provider].price_per_1m_usd
    logger.info("전체 실제 사용량 %s: %s", embedder.provider, cost_line(total, price))


if __name__ == "__main__":
    main()
