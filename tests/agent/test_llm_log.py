"""LLM 호출 기록 테스트 (Refs #33, #69). 실제 API는 부르지 않는다."""

import asyncio

import httpx
import pytest
from google.genai.errors import ClientError, ServerError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agent.intent import Intent, TaskName, extract_intent
from app.agent.intent_llm import INTENT_MODEL, make_intent_llm
from app.agent.llm_log import classify_error, start_llm_log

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
    assert call["cachedInputTokens"] is None  # 모르는 값은 0이 아니다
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
