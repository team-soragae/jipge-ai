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
    return [
        PassageHit(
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
        for chunk, title, url, dist in rows
    ]
