"""하루 LLM 호출 상한 테스트 (Refs #69). Valkey와 LLM은 가짜다."""

from typing import Any

import pytest
from langchain_core.runnables import RunnableLambda
from redis.exceptions import ConnectionError as ValkeyConnectionError

from app.agent import llm_limit
from app.agent.intent import Intent, extract_intent
from app.agent.intent_llm import IntentLLMSettings, make_intent_llm
from app.agent.llm_limit import (
    LLMCallBlockedError,
    LLMCallCountError,
    LLMCallLimitError,
    take_llm_call,
)
from app.agent.llm_log import start_llm_log


class FakeValkey:
    """Lua 스크립트가 하는 일을 흉내 낸다. 동시에 올 때의 동작은 실제 Valkey로 따로 확인한다."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def eval(self, script: str, numkeys: int, key: str, limit: int, ttl: int) -> int:
        if self.counts.get(key, 0) >= limit:
            return 0
        self.counts[key] = self.counts.get(key, 0) + 1
        return 1


@pytest.fixture
def valkey(monkeypatch: pytest.MonkeyPatch) -> FakeValkey:
    fake = FakeValkey()
    monkeypatch.setattr(llm_limit, "get_valkey", lambda: fake)
    return fake


@pytest.mark.anyio
async def test_blocks_after_limit(valkey: FakeValkey) -> None:
    await take_llm_call(2)
    await take_llm_call(2)
    with pytest.raises(LLMCallLimitError):
        await take_llm_call(2)
    assert list(valkey.counts.values()) == [2]  # 막힌 시도는 세지 않는다


@pytest.mark.anyio
async def test_valkey_error_blocks_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """횟수를 셀 수 없으면 부르지 않는다."""

    class BrokenValkey:
        async def eval(self, *args: Any) -> int:
            raise ValkeyConnectionError

    monkeypatch.setattr(llm_limit, "get_valkey", lambda: BrokenValkey())
    with pytest.raises(LLMCallCountError):
        await take_llm_call(2)


@pytest.mark.anyio
async def test_blocked_call_never_reaches_model_or_keyword(valkey: FakeValkey) -> None:
    """상한에 걸리면 모델을 부르지 않고, 키워드로 대신하지도 않는다. 실패한 호출은 센다."""
    called = 0

    async def model(messages: object) -> Intent:
        nonlocal called
        called += 1
        raise RuntimeError

    llm = make_intent_llm(RunnableLambda(model), 1, before_call=lambda: take_llm_call(1))
    log = start_llm_log()

    await extract_intent("동네 추천해줘", llm)  # 호출은 실패했지만 1회를 썼다
    with pytest.raises(LLMCallBlockedError):
        await extract_intent("동네 추천해줘", llm)

    assert called == 1
    assert len(log.calls) == 1  # 부르지 않은 호출은 기록에도 없다


@pytest.mark.parametrize("value, expected", [("", 500), ("0", 0), ("30", 30)])
def test_limit_setting(monkeypatch: pytest.MonkeyPatch, value: str, expected: int) -> None:
    monkeypatch.setenv("AGENT_LLM_DAILY_CALL_LIMIT", value)
    assert IntentLLMSettings(_env_file=None).daily_call_limit == expected


def test_negative_limit_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_LLM_DAILY_CALL_LIMIT", "-1")
    with pytest.raises(ValueError):
        IntentLLMSettings(_env_file=None)
