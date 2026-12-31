"""공고문 PDF를 청크로 나눠 임베딩하고 DB에 넣는다. (ai #53, 담당: 용현)

넣는 테이블: policy_notices, policy_notice_chunks

P0 범위는 공고 2건이다(서울시 청년월세, 국토부 청년월세). 서울시 공고에는 FAQ도 같은 공고의
근거 문서로 붙인다(청크의 source_title로 구분).

PDF 원본은 레포에 넣지 않는다. 각자 받은 PDF가 있는 폴더를 --pdf-dir로 준다.
파일 이름으로 찾으므로 하위 폴더에 있어도 된다.

임베딩은 유료 호출이다. 공급자는 --provider로 고른다(기본 openai, 단가는 embedding.PROVIDERS).
먼저 --dry-run으로 청크 수와 토큰 수(예상 금액)를 확인하고, 확인받은 뒤 실행한다.

실행 예:
    uv run python -m app.domains.policy.batch.ingest_notices --pdf-dir "<PDF 폴더>" --dry-run
    uv run python -m app.domains.policy.batch.ingest_notices \
        --pdf-dir "<PDF 폴더>" --provider openai

다시 실행하면 같은 공고의 청크를 지우고 새로 넣는다(공고 행은 갱신).

모델 비교(embedding_cache 참고):
    --store cache   DB는 그대로 두고 비교용 파일에만 저장 (예: Gemini)
    --store both    DB와 파일 둘 다 (기본)
    --export-db     DB에 이미 있는 벡터를 파일로 꺼낸다. API를 부르지 않아 비용 없음
"""

import argparse
import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass, field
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
from app.domains.policy.chunking import CHUNK_VERSION, Chunk, HeadingRule, chunk_pages
from app.domains.policy.embedding import (
    PROVIDERS,
    Embedder,
    EmbeddingProvider,
    embedding_input,
    make_embedder,
)
from app.domains.policy.schemas import ApplicationStatus, PolicyId

logger = logging.getLogger(__name__)

KRW_PER_USD = 1450  # 금액 보고용 대략 환율

# ---------------------------------------------------------------------------
# 문서별 청크 규칙
# ---------------------------------------------------------------------------
SEOUL_NOTICE_HEADINGS = (
    HeadingRule(0, re.compile(r"^(?P<label>[1-9]\.\s+\S.*)$")),  # "2. 신청 자격․요건"
    HeadingRule(1, re.compile(r"^(?P<label>□\s*\S.*)$")),  # "□ 자격 요건"
)
SEOUL_FAQ_HEADINGS = (
    HeadingRule(0, re.compile(r"^(?P<label>\S.*관련 Q&A)$")),  # "신청자격 관련 Q&A"
    HeadingRule(1, re.compile(r"^(?P<label>Q\d+)(\s|$)"), pull_previous_line=True),
)
MOLIT_CHAPTERS = (
    "추진 근거 및 체계|사업 개요|신청 및 접수|소득·재산 조사|지원 결정 및 통보"
    "|청년월세 지원금 지급|이의신청|사후관리"
)
MOLIT_HEADINGS = (
    HeadingRule(0, re.compile(rf"^[1-6]\s+(?P<label>{MOLIT_CHAPTERS})(\s|$)")),
    HeadingRule(1, re.compile(r"^(?P<label>Q\d+)\s+\S")),  # "Q2 나이는 …"
    HeadingRule(1, re.compile(r"^(?P<label>[①-⑳]\s*\S.*)$")),  # "③ 주거비부담 요건"
)
MOLIT_DROP = (re.compile(r"^Q A$"), re.compile(r"^&$"))  # Q&A 쪽 머리 장식


@dataclass(frozen=True)
class SourceSpec:
    """공고 하나에 딸린 근거 문서(PDF) 하나."""

    filename: str
    source_title: str
    first_page: int  # 넣을 첫 쪽(1부터). 목차·연락처·서식 쪽은 뺀다
    last_page: int
    headings: tuple[HeadingRule, ...]
    drop: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class NoticeSpec:
    notice_id: str
    policy_id: str
    provider: str
    title: str
    notice_date: date
    apply_start: date | None
    apply_end: date | None
    url: str
    sources: tuple[SourceSpec, ...] = field(default=())
    district: str | None = None  # NULL이면 서울 전체(국토부는 전국)

    @property
    def notice_year(self) -> int:
        return self.notice_date.year


# 출처 표기는 rules/policy-rules-2026.1.yaml의 sources와 맞춘다.
NOTICES: tuple[NoticeSpec, ...] = (
    NoticeSpec(
        notice_id="SEOUL_YOUTH_MONTHLY_RENT_2026",
        policy_id=PolicyId.SEOUL_YOUTH_MONTHLY_RENT,
        provider="SEOUL",
        title="서울특별시 공고 제2026-1440호 2026년 서울시 청년월세지원 모집 공고",
        notice_date=date(2026, 4, 30),
        apply_start=date(2026, 5, 6),
        apply_end=date(2026, 5, 19),
        url="https://housing.seoul.go.kr",
        sources=(
            SourceSpec(
                filename="26년 서울시 청년월세지원 모집 공고.pdf",
                source_title="2026년 서울시 청년월세지원 모집 공고",
                first_page=1,
                last_page=13,
                headings=SEOUL_NOTICE_HEADINGS,
            ),
            SourceSpec(
                filename="2026 서울시 청년월세지원 FAQ게시.pdf",
                source_title="2026년 서울시 청년월세지원 FAQ",
                first_page=10,  # 1~9쪽은 질문 목차
                last_page=39,
                headings=SEOUL_FAQ_HEADINGS,
            ),
        ),
    ),
    NoticeSpec(
        notice_id="MOLIT_YOUTH_MONTHLY_RENT_2026",
        policy_id=PolicyId.MOLIT_YOUTH_MONTHLY_RENT,
        provider="MOLIT",
        title="국토교통부 청년월세 지원사업 매뉴얼(2026.3)",
        notice_date=date(2026, 3, 1),  # 발행 2026.3 (일자 표기 없음). 규칙 YAML as_of_date와 같게
        apply_start=date(2026, 3, 30),
        apply_end=date(2026, 5, 29),
        url="https://www.bokjiro.go.kr",
        sources=(
            SourceSpec(
                filename="2026년 국토부 청년월세 지원사업 매뉴얼.pdf",
                source_title="청년월세 지원사업 매뉴얼(2026.3)",
                first_page=23,  # 1~22쪽은 목차·Q&A 목차·연락처
                last_page=86,  # 87쪽부터 서식
                headings=MOLIT_HEADINGS,
                drop=MOLIT_DROP,
            ),
        ),
    ),
)


@dataclass(frozen=True)
class NoticeChunk:
    notice_id: str
    source_title: str
    page: int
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
# PDF → 청크
# ---------------------------------------------------------------------------
def find_pdf(pdf_dir: Path, filename: str) -> Path:
    hits = sorted(pdf_dir.rglob(filename))
    if not hits:
        raise FileNotFoundError(f"{pdf_dir} 아래에 '{filename}' 파일이 없다")
    return hits[0]


def read_pages(path: Path, first: int, last: int) -> list[tuple[int, str]]:
    import pdfplumber  # 배치에서만 쓰므로 여기서 불러온다

    with pdfplumber.open(path) as pdf:
        last = min(last, len(pdf.pages))
        return [(n, pdf.pages[n - 1].extract_text() or "") for n in range(first, last + 1)]


def build_chunks(spec: NoticeSpec, pdf_dir: Path) -> list[NoticeChunk]:
    out: list[NoticeChunk] = []
    for src in spec.sources:
        pages = read_pages(find_pdf(pdf_dir, src.filename), src.first_page, src.last_page)
        chunks: list[Chunk] = chunk_pages(pages, src.headings, drop=src.drop)
        out += [
            NoticeChunk(spec.notice_id, src.source_title, c.page, c.clause, c.content)
            for c in chunks
        ]
    return out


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
    chunks: list[NoticeChunk],
    vectors: list[list[float]],
    embedding_model: str,
    today: date,
) -> None:
    from sqlalchemy import delete
    from sqlalchemy.dialects.postgresql import insert

    from app.db.session import get_sessionmaker
    from app.domains.policy.models import PolicyNotice, PolicyNoticeChunk

    row = {
        "notice_id": spec.notice_id,
        "policy_id": str(spec.policy_id),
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
) -> int | None:
    """공고별로 임베딩하고 저장한다. 실제 토큰 합계를 돌려준다(측정 불가면 None)."""
    price = PROVIDERS[embedder.provider].price_per_1m_usd
    today = date.today()
    total: int | None = 0
    all_vectors: list[list[float]] = []
    for spec, chunks in plan:
        result = await embedder.embed([c.embedding_text for c in chunks], kind="document")
        if to_db:
            await save(spec, chunks, result.vectors, embedder.model, today)
        all_vectors += result.vectors
        total = (
            None if total is None or result.total_tokens is None else total + result.total_tokens
        )
        logger.info(
            "%s: 청크 %d개 임베딩, 실제 사용량 %s",
            spec.notice_id,
            len(chunks),
            cost_line(result.total_tokens, price),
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


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pdf-dir", type=Path, required=True, help="공고문 PDF가 있는 폴더")
    parser.add_argument("--dry-run", action="store_true", help="청크·토큰 수만 보고 끝낸다")
    parser.add_argument("--dump", type=Path, help="청크를 JSONL로 저장(확인용, 커밋 금지)")
    parser.add_argument(
        "--provider",
        type=EmbeddingProvider,
        choices=list(EmbeddingProvider),
        default=EmbeddingProvider.OPENAI,
        help="임베딩 공급자 (기본 openai)",
    )
    parser.add_argument(
        "--store",
        choices=["both", "db", "cache"],
        default="both",
        help="저장 위치: DB, 비교용 파일, 둘 다(기본)",
    )
    parser.add_argument(
        "--export-db", action="store_true", help="DB 벡터를 비교용 파일로 꺼낸다(API 호출 없음)"
    )
    args = parser.parse_args()

    plan = [(spec, build_chunks(spec, args.pdf_dir)) for spec in NOTICES]
    all_texts = [c.embedding_text for _, chunks in plan for c in chunks]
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
    tokens = count_tokens(all_texts)
    for provider, ps in PROVIDERS.items():
        # Gemini는 토크나이저가 달라 cl100k 기준 근사값이다
        logger.info(
            "예상 사용량 %s(%s): %s", provider, ps.model, cost_line(tokens, ps.price_per_1m_usd)
        )

    if args.dump:
        with args.dump.open("w", encoding="utf-8") as f:
            for _, chunks in plan:
                for c in chunks:
                    f.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
        logger.info("청크를 %s에 저장", args.dump)

    if args.dry_run:
        return
    if args.export_db:
        path = asyncio.run(export_db_to_cache(plan))
        logger.info("DB 벡터를 %s에 저장 (API 호출 없음)", path)
        return
    embedder = make_embedder(args.provider)
    total = asyncio.run(
        embed_and_save(
            plan,
            embedder,
            to_db=args.store in ("both", "db"),
            to_cache=args.store in ("both", "cache"),
        )
    )
    price = PROVIDERS[args.provider].price_per_1m_usd
    logger.info("전체 실제 사용량 %s: %s", args.provider, cost_line(total, price))


if __name__ == "__main__":
    main()
