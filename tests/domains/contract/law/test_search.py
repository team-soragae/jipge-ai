"""법령 검색(contract_search_law) 테스트. (ai #67)

`db` 표시 테스트는 실행 중인 PostgreSQL이 필요하다(uv run pytest -m db). 끝나면 되돌린다.
"""

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import delete, update
from sqlalchemy.exc import OperationalError

from app.core.exceptions import ExternalAPIError
from app.core.llm_log import start_llm_log
from app.db.session import dispose_engine, get_engine
from app.domains.contract import tools
from app.domains.contract.config import ContractSettings
from app.domains.contract.law import embedding, search
from app.domains.contract.law.load_law import build_rows, replace_chunks
from app.domains.contract.law.split_law import OUTPUT
from app.domains.contract.models import EMBEDDING_DIM, ContractLawChunk
from app.schemas.tool_result import ToolResultStatus
from app.tools.registry import get_tool

TODAY = date(2026, 12, 31)
CHUNKS = json.loads(OUTPUT.read_text(encoding="utf-8"))
ROW = SimpleNamespace(
    law_code="HOUSING_LEASE_ACT",
    law_name="주택임대차보호법",
    article="제3조의2",
    title="보증금의 회수",
    content="제3조의2(보증금의 회수) 원문",
    url="https://www.law.go.kr/법령/주택임대차보호법/제3조의2",
    effective_date=date(2026, 1, 2),
    created_at=datetime(2026, 12, 27, 20, tzinfo=UTC),
    distance=0.25,
)


def _vector(*axes: int) -> list[float]:
    """axes 자리만 채운 벡터. 앞에 적은 자리일수록 크다."""
    vec = [0.0] * EMBEDDING_DIM
    for order, axis in enumerate(axes):
        vec[axis] = 10.0 - order
    return vec


class FakeConnection:
    """DB 연결 흉내. connect_error는 연결할 때, query_error는 검색할 때 나는 오류다."""

    def __init__(self, rows=(), connect_error=None, query_error=None) -> None:
        self.rows, self.connect_error, self.query_error = rows, connect_error, query_error

    async def __aenter__(self):
        if self.connect_error:
            raise self.connect_error
        return self

    async def __aexit__(self, *_) -> None:
        return None

    async def execute(self, _query):
        if self.query_error:
            raise self.query_error
        return SimpleNamespace(all=lambda: list(self.rows))


def _call_tool(monkeypatch, conn: FakeConnection):
    """등록된 Tool을 Agent처럼 부른다. 임베딩과 DB만 가짜다."""

    async def fake_embed(question: str, *, client: httpx.AsyncClient) -> list[float]:
        assert question == "보증금을 먼저 받을 수 있어?"
        return _vector(0)

    monkeypatch.setattr(search, "embed_query", fake_embed)
    monkeypatch.setattr(tools, "get_engine", lambda: SimpleNamespace(connect=lambda: conn))
    return get_tool("contract_search_law").ainvoke(
        {
            "question": "보증금을 먼저 받을 수 있어?",
            "execution_context": {"evaluation_date": TODAY},
        }
    )


@pytest.fixture
def use_key(monkeypatch) -> None:
    settings = ContractSettings(_env_file=None, google_api_key=SecretStr("test-key"))
    monkeypatch.setattr(embedding, "get_contract_settings", lambda: settings)


@pytest.mark.anyio
async def test_tool_returns_passages_with_source(monkeypatch) -> None:
    log = start_llm_log()
    result = await _call_tool(monkeypatch, FakeConnection([ROW]))

    assert result.status == ToolResultStatus.OK
    (passage,) = result.data.passages
    assert passage.text == ROW.content
    assert passage.score == 0.75
    (source,) = result.basis.sources
    assert (source.title, source.article) == ("주택임대차보호법", "제3조의2")
    assert source.as_of_date == ROW.effective_date
    assert source.chunk_id == passage.chunk_id == "HOUSING_LEASE_ACT:제3조의2"
    assert result.basis.evaluation_date == TODAY
    assert (result.rule_version, result.data_version) == (None, "law:2026-12-28")
    result.model_dump_json()  # 저장·전달할 수 있는 모양이다
    # 검색 품질은 남고 조항 원문은 남지 않는다
    [found] = log.searches
    assert (found["domain"], found["count"], found["topScore"]) == ("contract", 1, 0.75)
    assert found["sourceIds"] == [passage.chunk_id]
    assert ROW.content not in str(log)


@pytest.mark.parametrize("question", ["", "   ", "가" * (search.QUESTION_MAX_LENGTH + 1)])
def test_question_length_is_checked(question) -> None:
    with pytest.raises(ValidationError):
        search.LawSearchRequest(question=question, execution_context={"evaluation_date": TODAY})


@pytest.mark.anyio
async def test_question_embedding_waits_ten_seconds_without_retry(use_key, caplog) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.extensions["timeout"]["read"])
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ExternalAPIError) as e:
            await search.embed_question(client, "비밀 질문")

    assert calls == [10.0]
    assert e.value.message == search.LawSearchUnavailableError.message
    assert "503" in caplog.text  # 원인은 로그에서 찾는다
    assert "비밀 질문" not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "conn",
    [
        FakeConnection(),  # 법령을 저장하지 않은 서버
        FakeConnection(connect_error=ConnectionRefusedError()),
        FakeConnection(query_error=OperationalError("SELECT 비밀", {}, Exception("끊김"))),
    ],
)
async def test_search_failure_is_not_no_result(monkeypatch, caplog, conn) -> None:
    """찾지 못한 이유가 서버 문제면 "관련 법령이 없다"가 아니라 오류다."""
    with pytest.raises(ExternalAPIError) as e:
        await _call_tool(monkeypatch, conn)

    # 사용자에게 갈 수 있는 문구에는 내부 정보가 없다
    assert e.value.message == search.LawSearchUnavailableError.message
    assert "SELECT" not in caplog.text


@pytest.mark.db
@pytest.mark.anyio
async def test_db_returns_nearest_five_in_order() -> None:
    rows = build_rows(CHUNKS, [_vector(i) for i in range(len(CHUNKS))])
    async with get_engine().connect() as conn:
        trans = await conn.begin()
        await replace_chunks(conn, rows)
        result = await search.find_passages(conn, _vector(7, 3, 50, 1, 90, 20), TODAY)
        # 다른 모델로 저장한 조항은 비교하지 않는다
        await conn.execute(
            update(ContractLawChunk)
            .where(ContractLawChunk.article == CHUNKS[7]["article"])
            .values(embedding_model="other-model")
        )
        without_first = await search.find_passages(conn, _vector(7, 3), TODAY)
        await conn.execute(delete(ContractLawChunk))
        with pytest.raises(ExternalAPIError):
            await search.find_passages(conn, _vector(7), TODAY)
        await trans.rollback()
    await dispose_engine()

    passages = result.data.passages
    assert [p.text for p in passages] == [CHUNKS[i]["text"] for i in (7, 3, 50, 1, 90)]
    assert [p.score for p in passages] == sorted((p.score for p in passages), reverse=True)
    assert CHUNKS[7]["text"] not in [p.text for p in without_first.data.passages]
