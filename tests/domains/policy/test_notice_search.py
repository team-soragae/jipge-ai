"""공고문 원문 검색 테스트 (docs/tools/policy_search_notices.md, ai #53).

실제 임베딩 API는 부르지 않는다. 가짜 임베더와 축 벡터(한 칸만 1인 벡터)를 쓴다.
"""

import asyncio
from collections.abc import Sequence
from datetime import date

import pytest
from google.genai.errors import ClientError
from pydantic import ValidationError

from app.core.exceptions import ExternalAPIError
from app.core.llm_log import start_llm_log
from app.domains.policy import service
from app.domains.policy.embedding import EmbeddingProvider, EmbeddingResult
from app.domains.policy.models import EMBEDDING_DIM, EMBEDDING_MODEL
from app.domains.policy.notice_search import Neighbors, PassageHit
from app.domains.policy.schemas import (
    ExecutionContext,
    NoticeSearchOperation,
    PolicyId,
    PolicySearchRequest,
)
from app.schemas.tool_result import ToolResultStatus
from app.tools.registry import get_tool

CTX = ExecutionContext(evaluation_date=date(2026, 12, 28))
QUESTION = "군 복무 기간만큼 연령 상한을 늘려 주나요?"


def _vec(axis: int) -> list[float]:
    v = [0.0] * EMBEDDING_DIM
    v[axis] = 1.0
    return v


def request(**overrides) -> PolicySearchRequest:
    fields = {
        "operation": NoticeSearchOperation.SEARCH_PASSAGES,
        "question": QUESTION,
        "execution_context": CTX,
    }
    return PolicySearchRequest(**(fields | overrides))


class FakeEmbedder:
    provider = EmbeddingProvider.GEMINI
    model = EMBEDDING_MODEL

    def __init__(self, vector: list[float] | None = None, fail: bool = False) -> None:
        self.vector = vector or _vec(0)
        self.fail = fail
        self.calls: list[tuple[list[str], str]] = []

    async def embed(self, texts: Sequence[str], *, kind: str) -> EmbeddingResult:
        self.calls.append((list(texts), kind))
        if self.fail:
            raise RuntimeError("api down")
        return EmbeddingResult([self.vector], total_tokens=12, price_per_1m_usd=0.02)


def _hit(chunk_id: int, distance: float, **overrides) -> PassageHit:
    fields = {
        "chunk_id": chunk_id,
        "notice_id": "MOLIT_YOUTH_MONTHLY_RENT_2026",
        "notice_title": "국토교통부 청년월세 지원사업 매뉴얼(2026.3)",
        "source_title": "국토교통부 청년월세 지원사업 매뉴얼(2026.3)",
        "page": 31,
        "clause": "Q12",
        "content": "병역의무를 이행한 경우 복무 기간만큼 연령을 연장한다.",
        "url": "https://www.bokjiro.go.kr",
        "distance": distance,
    }
    return PassageHit(**(fields | overrides))


# ---------------------------------------------------------------------------
# 입력 검증 (명세 4·9절)
# ---------------------------------------------------------------------------


def test_request_defaults() -> None:
    req = request()
    assert req.top_k == 5
    assert req.policy_ids == []
    assert req.district_codes == []


@pytest.mark.parametrize("question", [None, "", "   "])
def test_search_passages_requires_question(question) -> None:
    with pytest.raises(ValidationError):
        request(question=question)


def test_question_length_limit() -> None:
    with pytest.raises(ValidationError):
        request(question="가" * 501)


@pytest.mark.parametrize("top_k", [0, 11])
def test_top_k_range(top_k: int) -> None:
    with pytest.raises(ValidationError):
        request(top_k=top_k)


def test_district_code_must_be_five_digits() -> None:
    with pytest.raises(ValidationError):
        request(district_codes=["1144"])


def test_list_notices_needs_no_question() -> None:
    req = request(operation=NoticeSearchOperation.LIST_NOTICES, question=None)
    assert req.question is None


# ---------------------------------------------------------------------------
# 검색 결과 모양 (명세 5·6절). DB 검색은 가짜로 바꾼다
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_search(monkeypatch):
    calls: list[dict] = []
    hits: list[PassageHit] = []

    async def fake(session, query_vector, **kwargs):
        calls.append({"vector": list(query_vector), **kwargs})
        return hits

    async def no_neighbors(session, found):
        return {}

    monkeypatch.setattr(service, "search_passages", fake)
    monkeypatch.setattr(service, "fetch_neighbors", no_neighbors)
    return calls, hits


@pytest.mark.anyio
async def test_question_embedded_as_query_and_passed_to_search(fake_search) -> None:
    calls, _ = fake_search
    embedder = FakeEmbedder(_vec(7))

    await service.search_notice_passages(
        request(top_k=3, policy_ids=[PolicyId.MOLIT_YOUTH_MONTHLY_RENT]),
        session=None,
        embedder=embedder,
    )

    assert embedder.calls == [([QUESTION], "query")]
    assert calls == [
        {
            "vector": _vec(7),
            "embedding_model": EMBEDDING_MODEL,
            "top_k": 3,
            "policy_ids": ["MOLIT_YOUTH_MONTHLY_RENT"],
        }
    ]


@pytest.mark.anyio
async def test_passages_keep_source_and_order(fake_search) -> None:
    _, hits = fake_search
    hits += [_hit(11, 0.2), _hit(5, 0.25, page=None, clause=None)]

    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert result.status is ToolResultStatus.OK
    assert result.data is not None
    assert result.data.notices == []
    first, second = result.data.passages
    assert (first.chunk_id, first.page, first.clause, first.score) == ("11", 31, "Q12", 0.8)
    assert str(first.url) == "https://www.bokjiro.go.kr/"
    assert (second.chunk_id, second.page, second.clause) == ("5", None, None)
    assert [s.chunk_id for s in result.basis.sources] == ["11", "5"]
    assert result.basis.sources[0].article == "Q12"
    assert result.basis.evaluation_date == date(2026, 12, 28)
    assert result.warnings == []
    assert result.rule_version is None
    assert result.data_version == f"chunk-v2:{EMBEDDING_MODEL}"


@pytest.mark.anyio
async def test_no_passage_returns_no_result(fake_search) -> None:
    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert result.status is ToolResultStatus.NO_RESULT
    assert result.data is not None
    assert result.data.passages == []
    assert [w.code for w in result.warnings] == ["POLICY_NO_SUPPORTING_PASSAGE"]


@pytest.mark.anyio
async def test_passages_below_min_score_are_dropped(fake_search) -> None:
    """자료에 없는 질문이면 가장 비슷한 문단도 점수가 낮다. 기준 미만은 빼고 NO_RESULT."""
    _, hits = fake_search
    hits += [_hit(11, 0.29), _hit(5, 0.31)]  # 점수 0.71, 0.69

    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert [p.chunk_id for p in result.data.passages] == ["11"]

    hits[:] = [_hit(5, 0.31)]
    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())
    assert result.status is ToolResultStatus.NO_RESULT
    assert [w.code for w in result.warnings] == ["POLICY_NO_SUPPORTING_PASSAGE"]


@pytest.mark.anyio
async def test_neighbor_chunks_are_attached_in_order(fake_search, monkeypatch) -> None:
    """표가 청크 경계에서 끊겨도 같은 조항의 뒤·앞 문단을 붙여 기준 숫자가 빠지지 않게 한다."""
    _, hits = fake_search
    hits += [_hit(11, 0.2), _hit(12, 0.22), _hit(30, 0.25)]

    async def neighbors(session, found):
        return {
            11: Neighbors(before="앞 문단", after="뒤 문단: 소득 100% 이하"),
            12: Neighbors(),
            30: Neighbors(after="다른 문단 뒤"),
        }

    monkeypatch.setattr(service, "fetch_neighbors", neighbors)
    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    first, second = result.data.passages
    assert first.chunk_id == "11"
    assert first.content.splitlines() == [
        "앞 문단",
        _hit(11, 0.2).content,
        "뒤 문단: 소득 100% 이하",
    ]
    # 12는 11의 뒤 문단으로 이미 나왔다. 같은 글을 두 번 보여 주지 않는다
    assert second.chunk_id == "30"
    assert second.content.endswith("다른 문단 뒤")


def test_context_respects_max_chars() -> None:
    hit = _hit(11, 0.2)
    near = Neighbors(before="앞" * 10, after="뒤" * service.CONTEXT_MAX_CHARS)
    content, used = service.with_context(hit, near)
    assert content == "앞" * 10 + "\n" + hit.content  # 너무 긴 뒤 문단은 붙이지 않는다
    assert used == {10, 11}


@pytest.mark.anyio
async def test_embedding_failure_is_external_error(fake_search) -> None:
    with pytest.raises(ExternalAPIError):
        await service.search_notice_passages(
            request(), session=None, embedder=FakeEmbedder(fail=True)
        )


@pytest.mark.anyio
async def test_log_has_no_question_text(fake_search, caplog) -> None:
    caplog.set_level("INFO", logger=service.__name__)
    await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert caplog.records
    assert all(QUESTION not in r.getMessage() for r in caplog.records)


@pytest.mark.anyio
async def test_usage_and_quality_are_recorded_without_text(fake_search) -> None:
    """토큰과 검색 품질은 남고, 질문과 문단 내용은 남지 않는다 (ai #69)."""
    _, hits = fake_search
    hits += [_hit(11, 0.2), _hit(5, 0.35), _hit(7, 0.4, notice_id="SH_2026")]
    log = start_llm_log()

    await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    [call] = log.calls
    assert (call["domain"], call["kind"], call["model"]) == ("policy", "EMBEDDING", EMBEDDING_MODEL)
    assert (call["inputTokens"], call["status"], call["attempt"]) == (12, "OK", None)
    assert call["inputChars"] == len(QUESTION)
    [found] = log.searches
    assert (found["domain"], found["count"], found["topScore"]) == ("policy", 3, 0.8)
    assert found["sourceIds"] == ["MOLIT_YOUTH_MONTHLY_RENT_2026", "SH_2026"]
    assert QUESTION not in str(log)
    assert all(hit.content not in str(log) and hit.source_title not in str(log) for hit in hits)


@pytest.mark.anyio
async def test_filtered_passages_are_still_recorded(fake_search) -> None:
    """점수가 낮아 답변에서 뺀 문단도 검색 품질에는 남는다."""
    _, hits = fake_search
    hits += [_hit(11, 0.4), _hit(5, 0.5)]
    log = start_llm_log()

    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert result.status is ToolResultStatus.NO_RESULT
    [found] = log.searches
    assert (found["count"], found["topScore"]) == (2, 0.6)


@pytest.mark.anyio
async def test_hit_positions_mark_returned_passages(fake_search, monkeypatch) -> None:
    """찾은 문단마다 위치를 순위대로 남기고, Tool이 돌려준 문단만 returned다.

    답변이 LLM 요약으로 바뀌어도 어떤 문단을 보고 답했는지 턴 기록에서 찾을 수 있어야 한다.
    """
    _, hits = fake_search
    hits += [
        _hit(11, 0.2),
        _hit(12, 0.22, clause="Q13"),  # 11의 뒤 문단으로 붙어 나온다
        _hit(30, 0.25, notice_id="SH_2026", page=36, clause=None),
        _hit(40, 0.5),  # 점수가 낮아 뺀다
    ]

    async def neighbors(session, found):
        return {11: Neighbors(after="뒤 문단")}

    monkeypatch.setattr(service, "fetch_neighbors", neighbors)
    log = start_llm_log()

    result = await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    assert [p.chunk_id for p in result.data.passages] == ["11", "30"]
    [found] = log.searches
    assert found["hits"] == [
        {
            "sourceId": "MOLIT_YOUTH_MONTHLY_RENT_2026",
            "page": 31,
            "clause": "Q12",
            "score": 0.8,
            "returned": True,
        },
        {
            "sourceId": "MOLIT_YOUTH_MONTHLY_RENT_2026",
            "page": 31,
            "clause": "Q13",
            "score": 0.78,
            "returned": False,
        },
        {"sourceId": "SH_2026", "page": 36, "clause": None, "score": 0.75, "returned": True},
        {
            "sourceId": "MOLIT_YOUTH_MONTHLY_RENT_2026",
            "page": 31,
            "clause": "Q12",
            "score": 0.5,
            "returned": False,
        },
    ]
    assert all(hit.content not in str(log) for hit in hits)


@pytest.mark.anyio
async def test_search_is_recorded_when_neighbors_fail(fake_search, monkeypatch) -> None:
    """앞뒤 문단을 가져오다 실패해도 검색 품질과 위치는 남는다. 돌려준 문단은 없다."""
    _, hits = fake_search
    hits.append(_hit(11, 0.2))

    async def broken(session, found):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "fetch_neighbors", broken)
    log = start_llm_log()

    with pytest.raises(RuntimeError):
        await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    [found] = log.searches
    assert (found["count"], found["topScore"]) == (1, 0.8)
    assert [hit["returned"] for hit in found["hits"]] == [False]


@pytest.mark.anyio
async def test_empty_search_is_recorded(fake_search) -> None:
    log = start_llm_log()

    await service.search_notice_passages(request(), session=None, embedder=FakeEmbedder())

    [found] = log.searches
    assert (found["count"], found["topScore"], found["sourceIds"]) == (0, None, [])
    assert found["hits"] == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error, raised, reason",
    [
        (ClientError(429, {}), ExternalAPIError, "RATE_LIMITED"),
        (ValueError(QUESTION), ExternalAPIError, "INVALID_OUTPUT"),
        (asyncio.CancelledError(), asyncio.CancelledError, "CANCELLED"),
    ],
)
async def test_failed_embedding_is_recorded(
    fake_search, monkeypatch, error, raised, reason
) -> None:
    """실패와 취소도 남긴다. 토큰은 0이 아니라 null이고, 검색하지 않았으니 품질은 없다."""
    embedder = FakeEmbedder()

    async def broken(texts, *, kind):
        raise error

    monkeypatch.setattr(embedder, "embed", broken)
    log = start_llm_log()

    with pytest.raises(raised):
        await service.search_notice_passages(request(), session=None, embedder=embedder)

    [call] = log.calls
    assert (call["status"], call["errorType"], call["inputTokens"]) == ("ERROR", reason, None)
    assert call["inputChars"] == len(QUESTION)  # 실패해도 과금됐을 수 있어 추정할 수 있게 남긴다
    assert log.searches == []
    assert QUESTION not in str(log)


@pytest.mark.anyio
async def test_missing_api_key_is_external_error(monkeypatch) -> None:
    def no_key():
        raise RuntimeError(".env에 POLICY_GOOGLE_API_KEY가 없다")

    monkeypatch.setattr(service, "make_embedder", no_key)
    with pytest.raises(ExternalAPIError):
        await service.policy_search_notices(request())


def test_tool_registered() -> None:
    tool = get_tool("policy_search_notices")
    assert tool.metadata == {"domain": "policy"}
    assert "question" in tool.args_schema.model_fields


# ---------------------------------------------------------------------------
# DB (jipge-infra DB 실행 후 uv run pytest -m db). 테스트 공고만 정책 필터로 골라 본다
# ---------------------------------------------------------------------------
TEST_NOTICE_ID = "test_search_notice"
TEST_POLICY_ID = "TEST_SEARCH_POLICY"


@pytest.fixture
async def search_fixture():
    from sqlalchemy import delete

    from app.db.session import dispose_engine, get_sessionmaker
    from app.domains.policy.models import PolicyNotice, PolicyNoticeChunk

    async def wipe() -> None:
        async with get_sessionmaker()() as s, s.begin():
            await s.execute(delete(PolicyNotice).where(PolicyNotice.notice_id == TEST_NOTICE_ID))

    await wipe()
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            PolicyNotice(
                notice_id=TEST_NOTICE_ID,
                policy_id=TEST_POLICY_ID,
                provider="SEOUL",
                title="테스트 공고",
                notice_date=date(2026, 4, 30),
                notice_year=2026,
                apply_status="CLOSED",
                url="https://example.com/notice",
            )
        )
        await s.flush()
        for axis, page, model in [
            (0, 1, EMBEDDING_MODEL),
            (1, 2, EMBEDDING_MODEL),
            (2, 3, EMBEDDING_MODEL),
            (0, 4, "other-model"),  # 질문과 같은 방향이지만 모델이 달라 빠져야 한다
        ]:
            s.add(
                PolicyNoticeChunk(
                    notice_id=TEST_NOTICE_ID,
                    source_title="테스트 FAQ",
                    page=page,
                    clause=f"Q{page}",
                    content=f"본문{page}",
                    embedding=_vec(axis),
                    embedding_model=model,
                )
            )
    yield
    await wipe()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_db_search_orders_by_distance_and_filters(search_fixture) -> None:
    from app.db.session import get_sessionmaker
    from app.domains.policy.notice_search import search_passages

    query = [0.0] * EMBEDDING_DIM
    query[0], query[1] = 0.9, 0.1  # 0번 축에 가장 가깝고 그다음 1번 축

    async with get_sessionmaker()() as s:
        hits = await search_passages(
            s, query, embedding_model=EMBEDDING_MODEL, top_k=2, policy_ids=[TEST_POLICY_ID]
        )

    assert [(h.page, h.clause) for h in hits] == [(1, "Q1"), (2, "Q2")]
    assert hits[0].distance < hits[1].distance
    assert hits[0].notice_title == "테스트 공고"
    assert hits[0].source_title == "테스트 FAQ"
    assert hits[0].url == "https://example.com/notice"


@pytest.mark.db
@pytest.mark.anyio
async def test_db_search_unknown_policy_returns_nothing(search_fixture) -> None:
    from app.db.session import get_sessionmaker
    from app.domains.policy.notice_search import search_passages

    async with get_sessionmaker()() as s:
        hits = await search_passages(
            s, _vec(0), embedding_model=EMBEDDING_MODEL, top_k=5, policy_ids=["NO_SUCH_POLICY"]
        )
    assert hits == []


@pytest.mark.db
@pytest.mark.anyio
async def test_db_neighbors_only_from_same_clause() -> None:
    """앞뒤 청크는 같은 문서·같은 조항일 때만 붙인다. 다른 조항은 다른 내용일 수 있다."""
    from sqlalchemy import delete

    from app.db.session import dispose_engine, get_sessionmaker
    from app.domains.policy.models import PolicyNotice, PolicyNoticeChunk
    from app.domains.policy.notice_search import fetch_neighbors

    notice_id = "test_neighbor_notice"

    async def wipe() -> None:
        async with get_sessionmaker()() as s, s.begin():
            await s.execute(delete(PolicyNotice).where(PolicyNotice.notice_id == notice_id))

    await wipe()
    try:
        async with get_sessionmaker()() as s, s.begin():
            s.add(
                PolicyNotice(
                    notice_id=notice_id,
                    provider="SEOUL",
                    title="테스트 공고",
                    notice_date=date(2026, 4, 30),
                    notice_year=2026,
                    apply_status="CLOSED",
                    url="https://example.com/notice",
                )
            )
            await s.flush()
            chunks = [
                PolicyNoticeChunk(
                    notice_id=notice_id,
                    source_title="테스트 공고문",
                    page=1,
                    clause=clause,
                    content=content,
                    embedding=_vec(0),
                    embedding_model=EMBEDDING_MODEL,
                )
                for clause, content in [
                    ("입주대상", "표 머리글"),
                    ("입주대상", "1순위 행"),
                    ("일정", "접수"),
                ]
            ]
            for chunk in chunks:  # id가 이 순서로 이어지게 하나씩 넣는다
                s.add(chunk)
                await s.flush()
            middle = chunks[1]
            hit = PassageHit(
                chunk_id=middle.id,
                notice_id=notice_id,
                notice_title="테스트 공고",
                source_title="테스트 공고문",
                page=1,
                clause="입주대상",
                content="1순위 행",
                url="https://example.com/notice",
                distance=0.1,
            )
        async with get_sessionmaker()() as s:
            found = await fetch_neighbors(s, [hit])
        assert found[hit.chunk_id] == Neighbors(before="표 머리글", after=None)
    finally:
        await wipe()
        await dispose_engine()
