"""LLM 호출 기록 테스트 (Refs #33, #69). 실제 API는 부르지 않는다."""

import asyncio
from contextvars import Context

import httpx
import pytest
from google.genai.errors import ClientError, ServerError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agent.intent import Intent, TaskName, extract_intent
from app.agent.intent_llm import INTENT_MODEL, make_intent_llm
from app.core.llm_log import (
    SearchHit,
    classify_error,
    record_call,
    record_search,
    start_llm_log,
)

TEXT = "강남역 근처 동네 추천해줘"
FOUND = Intent(task=TaskName.RECOMMEND_REGIONS, slots=[])
BAD_KEY = {"error": {"status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}


def wrapped(cause: Exception) -> Exception:
    """langchain처럼 제공사 오류를 다른 예외로 감싼다."""
    error = RuntimeError(TEXT)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    "error, reason",
    [
        (TimeoutError(), "TIMEOUT"),
        (wrapped(httpx.ReadTimeout("slow")), "TIMEOUT"),
        (wrapped(ClientError(400, BAD_KEY)), "AUTH"),  # 틀린 키는 401이 아니라 400으로 온다
        (ClientError(403, {}), "AUTH"),
        (wrapped(ClientError(429, {})), "RATE_LIMITED"),
        (ServerError(503, {}), "UPSTREAM_5XX"),
        (ValueError("형식이 다름"), "INVALID_OUTPUT"),
        (ClientError(400, {}), "UNKNOWN"),
        (RuntimeError(TEXT), "UNKNOWN"),
    ],
)
def test_classify_error(error: Exception, reason: str) -> None:
    assert classify_error(error) == reason


@pytest.mark.anyio
async def test_call_records_tokens() -> None:
    """토큰 수를 응답에서 읽는다."""
    answer = AIMessage(
        "{}",
        response_metadata={"model_name": INTENT_MODEL},
        usage_metadata={
            "input_tokens": 792,
            "output_tokens": 85,
            "total_tokens": 877,
            "output_token_details": {"reasoning": 10},
        },
    )
    model = FakeMessagesListChatModel(responses=[answer]) | RunnableLambda(lambda _: FOUND)
    log = start_llm_log()

    await extract_intent(TEXT, make_intent_llm(model, 1))

    [call] = log.calls
    assert (call["inputTokens"], call["outputTokens"], call["reasoningTokens"]) == (792, 85, 10)
    assert (call["model"], call["status"], call["errorType"]) == (INTENT_MODEL, "OK", None)
    assert (call["domain"], call["kind"], call["attempt"]) == ("agent", "LLM", 1)
    assert call["cachedInputTokens"] is None  # 모르는 값은 0이 아니다
    assert call["inputChars"] is None  # 토큰 수가 있어 글자 수는 남기지 않는다
    assert log.fallback_reason is None


@pytest.mark.anyio
async def test_failed_call_records_reason_without_text() -> None:
    """실패하면 원인만 남기고, 토큰은 0이 아니라 null이다. 사용자 문장은 남지 않는다."""

    async def broken(messages: object) -> Intent:
        raise wrapped(ClientError(429, {}))

    log = start_llm_log()

    intent = await extract_intent(TEXT, make_intent_llm(RunnableLambda(broken), 1))

    [call] = log.calls
    assert intent.task == TaskName.RECOMMEND_REGIONS  # 키워드로 이어 간다
    assert (call["status"], call["errorType"], call["inputTokens"]) == (
        "ERROR",
        "RATE_LIMITED",
        None,
    )
    assert log.fallback_reason == "RATE_LIMITED"
    assert "강남역" not in str(log)


@pytest.mark.anyio
async def test_cancelled_call_is_recorded() -> None:
    """턴의 시간 제한에 걸려 취소된 호출도 남긴다. 이미 과금됐을 수 있다."""

    async def slow(messages: object) -> Intent:
        await asyncio.sleep(60)
        return FOUND

    log = start_llm_log()

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await extract_intent(TEXT, make_intent_llm(RunnableLambda(slow), 10))

    assert [call["errorType"] for call in log.calls] == ["CANCELLED"]


@pytest.mark.anyio
async def test_concurrent_turns_do_not_mix() -> None:
    """동시에 실행한 턴의 호출이 서로의 기록에 들어가지 않는다."""

    async def model(messages: object) -> Intent:
        await asyncio.sleep(0.01)
        return FOUND

    async def turn(calls: int) -> int:
        log = start_llm_log()
        for _ in range(calls):
            await extract_intent(TEXT, make_intent_llm(RunnableLambda(model), 1))
        return len(log.calls)

    assert await asyncio.gather(turn(1), turn(3)) == [1, 3]


def test_embedding_call_keeps_unknown_values_null() -> None:
    """임베딩은 입력 토큰만 있다. 모르는 시도 횟수와 토큰 수는 null이다."""
    log = start_llm_log()

    for tokens in (12, None):
        record_call(
            domain="policy",
            kind="EMBEDDING",
            operation="embed_question",
            model="embedding-model",
            latency_ms=5,
            usage={"input_tokens": tokens},
            error_type=None,
            attempt=None,
        )

    known, unknown = log.calls
    assert (known["domain"], known["kind"], known["attempt"]) == ("policy", "EMBEDDING", None)
    assert (known["inputTokens"], known["outputTokens"]) == (12, None)
    assert unknown["inputTokens"] is None


def test_search_records_quality() -> None:
    """찾은 개수는 문단 수, 출처는 중복을 뺀 문서다. 0건도 남는다."""
    log = start_llm_log()

    record_search(
        domain="policy",
        operation="search_notices",
        scores=[0.81234, 0.7, 0.6],
        source_ids=["B", "A", "B"],
    )
    record_search(domain="policy", operation="search_notices", scores=[], source_ids=[])

    found, empty = log.searches
    assert found == {
        "domain": "policy",
        "operation": "search_notices",
        "count": 3,
        "topScore": 0.8123,
        "sourceIds": ["B", "A"],
    }
    assert (empty["count"], empty["topScore"], empty["sourceIds"]) == (0, None, [])


def test_search_records_hit_positions_without_text() -> None:
    """hits를 넘기면 문단마다 위치를 순위대로 남긴다. 넘기지 않으면 hits 칸이 없다(법령 검색)."""
    log = start_llm_log()

    record_search(
        domain="policy",
        operation="search_notices",
        scores=[0.81234, 0.6],
        source_ids=["A", "B"],
        hits=[
            SearchHit(source_id="A", page=36, clause="가. 자격", score=0.81234, returned=True),
            SearchHit(source_id="B", page=None, clause=None, score=0.6, returned=False),
        ],
    )
    record_search(domain="contract", operation="search_law", scores=[0.9], source_ids=["L"])

    with_hits, without = log.searches
    assert with_hits["hits"] == [
        {"sourceId": "A", "page": 36, "clause": "가. 자격", "score": 0.8123, "returned": True},
        {"sourceId": "B", "page": None, "clause": None, "score": 0.6, "returned": False},
    ]
    assert "hits" not in without


def test_recording_outside_turn_does_nothing() -> None:
    """적재 배치나 평가처럼 턴 밖에서 불러도 오류가 나지 않는다."""

    def record() -> None:
        record_search(domain="policy", operation="search_notices", scores=[0.5], source_ids=["A"])
        record_call(
            domain="policy",
            kind="EMBEDDING",
            operation="embed_question",
            model="embedding-model",
            latency_ms=1,
            usage=None,
            error_type=None,
        )

    Context().run(record)  # 기록장이 없는 빈 맥락에서 부른다
