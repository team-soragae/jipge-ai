"""법령 임베딩·저장 테스트. (ai #67)

`db` 표시 테스트는 실행 중인 PostgreSQL이 필요하다(uv run pytest -m db). 끝나면 되돌린다.
"""

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.llm_log import start_llm_log
from app.db.session import dispose_engine, get_engine
from app.domains.contract.config import ContractSettings
from app.domains.contract.law import embedding
from app.domains.contract.law.load_law import build_rows, replace_chunks
from app.domains.contract.law.split_law import OUTPUT
from app.domains.contract.models import EMBEDDING_DIM, ContractLawChunk

CHUNKS = json.loads(OUTPUT.read_text(encoding="utf-8"))


def _unit(axis: int) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    vec[axis] = 1.0
    return vec


def _use_key(monkeypatch, key: str | None) -> None:
    settings = ContractSettings(_env_file=None, google_api_key=SecretStr(key) if key else None)
    monkeypatch.setattr(embedding, "get_contract_settings", lambda: settings)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_google_key_uses_contract_name(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "old-shared-key")
    monkeypatch.setenv("CONTRACT_GOOGLE_API_KEY", "contract-key")

    settings = ContractSettings(_env_file=None)

    assert settings.google_api_key.get_secret_value() == "contract-key"


def test_rows_keep_source_and_fit_columns() -> None:
    rows = build_rows(CHUNKS, [_unit(0)] * len(CHUNKS))

    assert len({(r["law_code"], r["article"]) for r in rows}) == len(rows) == 118
    columns = ContractLawChunk.__table__.c
    for row in rows:
        assert row["content"] and row["url"].startswith("https://www.law.go.kr/")
        for name in ("law_code", "law_name", "article", "title", "url"):
            assert len(row[name]) <= columns[name].type.length


@pytest.mark.anyio
async def test_embed_documents_batches_and_retries(monkeypatch) -> None:
    _use_key(monkeypatch, "test-key")
    monkeypatch.setattr(embedding, "RETRY_WAITS", (0.0,))
    sizes = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "test-key"
        requests = json.loads(request.content)["requests"]
        sizes.append(len(requests))
        if len(sizes) == 1:
            return httpx.Response(429)
        assert {r["taskType"] for r in requests} == {"RETRIEVAL_DOCUMENT"}
        return httpx.Response(200, json={"embeddings": [{"values": _unit(0)}] * len(requests)})

    async with _client(handler) as client:
        vectors = await embedding.embed_documents(["조항"] * 60, client=client)

    assert len(vectors) == 60
    assert sizes == [50, 50, 10]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(429),
        httpx.Response(400, text="비밀 질문"),
        httpx.Response(200, json={"embeddings": [{"values": [1.0]}]}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="JSON이 아닌 응답"),
    ],
)
async def test_embed_query_fails_without_leaking_question(monkeypatch, response) -> None:
    _use_key(monkeypatch, "test-key")

    async with _client(lambda _: response) as client:
        with pytest.raises(embedding.EmbeddingError) as e:
            await embedding.embed_query("비밀 질문", client=client)

    assert "비밀 질문" not in str(e.value)
    assert "test-key" not in str(e.value)


@pytest.mark.anyio
async def test_embed_query_needs_key(monkeypatch) -> None:
    _use_key(monkeypatch, None)
    log = start_llm_log()

    async with _client(lambda _: httpx.Response(200)) as client:
        with pytest.raises(embedding.EmbeddingError, match="CONTRACT_GOOGLE_API_KEY"):
            await embedding.embed_query("질문", client=client)

    assert log.calls == []  # API를 부르지 않았다


@pytest.mark.anyio
@pytest.mark.parametrize(
    "extra, tokens",
    [
        ({"usageMetadata": {"promptTokenCount": 12}}, 12),
        ({"usageMetadata": {}}, None),
        ({}, None),  # 모르는 토큰 수는 0이 아니다
    ],
)
async def test_embed_query_records_tokens(monkeypatch, extra, tokens) -> None:
    _use_key(monkeypatch, "test-key")
    log = start_llm_log()
    response = httpx.Response(200, json={"embeddings": [{"values": _unit(0)}], **extra})

    async with _client(lambda _: response) as client:
        vector = await embedding.embed_query("비밀 질문", client=client)

    assert vector == _unit(0)
    [call] = log.calls
    assert (call["domain"], call["kind"], call["attempt"]) == ("contract", "EMBEDDING", 1)
    assert (call["status"], call["inputTokens"]) == ("OK", tokens)
    assert call["inputChars"] == len("비밀 질문")
    assert "비밀 질문" not in str(log)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "outcome, reason",
    [
        (httpx.Response(400, text="API_KEY_INVALID 비밀 질문"), "AUTH"),
        (httpx.Response(429), "RATE_LIMITED"),
        (httpx.Response(503), "UPSTREAM_5XX"),
        (httpx.Response(200, json={}), "INVALID_OUTPUT"),
        (httpx.Response(200, json={"embeddings": [{"values": [1.0]}]}), "INVALID_OUTPUT"),
        (httpx.ReadTimeout("비밀 질문"), "TIMEOUT"),
        (httpx.ConnectError("비밀 질문"), "UNKNOWN"),
        (asyncio.CancelledError(), "CANCELLED"),
    ],
)
async def test_embed_query_records_failure(monkeypatch, outcome, reason) -> None:
    _use_key(monkeypatch, "test-key")
    log = start_llm_log()

    def handler(_: httpx.Request) -> httpx.Response:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async with _client(handler) as client:
        with pytest.raises((embedding.EmbeddingError, asyncio.CancelledError)):
            await embedding.embed_query("비밀 질문", client=client)

    [call] = log.calls
    assert (call["status"], call["errorType"], call["inputTokens"]) == ("ERROR", reason, None)
    assert "비밀 질문" not in str(log)


@pytest.mark.db
@pytest.mark.anyio
async def test_db_replace_and_search() -> None:
    rows = build_rows(CHUNKS, [_unit(i) for i in range(len(CHUNKS))])
    async with get_engine().connect() as conn:
        trans = await conn.begin()
        await replace_chunks(conn, rows)
        await replace_chunks(conn, rows)  # 다시 넣어도 늘어나지 않는다
        count = await conn.scalar(select(func.count()).select_from(ContractLawChunk))
        nearest = await conn.scalar(
            select(ContractLawChunk.article)
            .order_by(ContractLawChunk.embedding.cosine_distance(_unit(3)))
            .limit(1)
        )
        await trans.rollback()
    await dispose_engine()

    assert count == len(CHUNKS)
    assert nearest == CHUNKS[3]["article"]
