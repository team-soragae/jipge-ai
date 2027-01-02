"""공고문 원문 문단 벡터 검색. (담당: 용현)

질문 벡터와 `policy_notice_chunks.embedding`의 코사인 거리로 가까운 청크를 찾는다.
- 점수 기준(threshold)은 여기서 두지 않고 service의 MIN_PASSAGE_SCORE로 거른다.
- 질문과 같은 임베딩 모델로 만든 청크만 찾는다. 모델이 다르면 벡터를 비교할 수 없다.
- 청크가 수백 개일 때는 Postgres가 HNSW 대신 전체 비교(정확한 순서)를 고른다.
  수만 개로 늘면 HNSW 인덱스를 쓴다. 정책 필터와 HNSW를 같이 쓰면 결과가 top_k보다
  적을 수 있으니 그때 pgvector iterative scan을 검토한다.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.policy.models import PolicyNotice, PolicyNoticeChunk


@dataclass(frozen=True)
class PassageHit:
    chunk_id: int
    notice_id: str
    notice_title: str
    source_title: str
    page: int | None
    clause: str | None
    content: str
    url: str
    distance: float  # 코사인 거리. 0이면 같은 방향

    @property
    def score(self) -> float:
        return 1.0 - self.distance


async def search_passages(
    session: AsyncSession,
    query_vector: Sequence[float],
    *,
    embedding_model: str,
    top_k: int,
    policy_ids: Sequence[str] = (),
) -> list[PassageHit]:
    """질문 벡터와 가까운 순서로 청크 top_k개를 돌려준다. policy_ids가 있으면 그 정책 공고만."""
    distance = PolicyNoticeChunk.embedding.cosine_distance(list(query_vector)).label("distance")
    stmt = (
        select(PolicyNoticeChunk, PolicyNotice.title, PolicyNotice.url, distance)
        .join(PolicyNotice, PolicyNotice.notice_id == PolicyNoticeChunk.notice_id)
        .where(PolicyNoticeChunk.embedding_model == embedding_model)
        .order_by(distance, PolicyNoticeChunk.id)
        .limit(top_k)
    )
    if policy_ids:
        stmt = stmt.where(PolicyNotice.policy_id.in_(list(policy_ids)))

    rows = (await session.execute(stmt)).all()
    return [_hit_from_row(chunk, title, url, dist) for chunk, title, url, dist in rows]


@dataclass(frozen=True)
class Neighbors:
    """찾은 청크와 같은 문서·같은 조항의 바로 앞뒤 청크 본문. 없으면 None."""

    before: str | None = None
    after: str | None = None


async def fetch_neighbors(
    session: AsyncSession, hits: Sequence[PassageHit]
) -> dict[int, Neighbors]:
    """찾은 청크마다 앞뒤 청크를 찾는다. 키는 찾은 청크의 chunk_id.

    한 문서의 청크는 적재할 때 순서대로 한 번에 넣어 id가 이어진다(ingest_notices.save).
    표나 조건이 청크 경계에서 끊겨도 기준 숫자가 바로 다음 청크에 있으면 함께 보여 주려고 쓴다.
    조항이 없거나 다른 청크는 붙이지 않는다(다른 내용일 수 있다).
    """
    if not hits:
        return {}
    ids = {h.chunk_id + d for h in hits for d in (-1, 1)}
    stmt = select(
        PolicyNoticeChunk.id,
        PolicyNoticeChunk.notice_id,
        PolicyNoticeChunk.source_title,
        PolicyNoticeChunk.clause,
        PolicyNoticeChunk.content,
    ).where(PolicyNoticeChunk.id.in_(sorted(ids)))
    by_id = {row.id: row for row in (await session.execute(stmt)).all()}

    def same_section(hit: PassageHit, other_id: int) -> str | None:
        row = by_id.get(other_id)
        if row is None or hit.clause is None:
            return None
        same = (row.notice_id, row.source_title, row.clause) == (
            hit.notice_id,
            hit.source_title,
            hit.clause,
        )
        return row.content if same else None

    return {
        h.chunk_id: Neighbors(
            before=same_section(h, h.chunk_id - 1), after=same_section(h, h.chunk_id + 1)
        )
        for h in hits
    }


def _hit_from_row(chunk: PolicyNoticeChunk, title: str, url: str, dist: float) -> PassageHit:
    return PassageHit(
        chunk_id=chunk.id,
        notice_id=chunk.notice_id,
        notice_title=title,
        source_title=chunk.source_title,
        page=chunk.page,
        clause=chunk.clause,
        content=chunk.content,
        url=url,
        distance=float(dist),
    )
