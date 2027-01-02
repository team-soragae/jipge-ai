"""Gemini 연결 테스트. 모델은 가짜로 대신하고 실제 API는 부르지 않는다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_intent_llm.py -v
"""

import asyncio
import hashlib
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.runnables import RunnableLambda

from app.agent import intent_llm
from app.agent.intent import Intent, TaskName, extract_intent
from app.agent.intent_llm import get_intent_llm, make_intent_llm, require_intent_key_in_prod
from app.agent.prompts import INTENT_PROMPT, INTENT_PROMPT_VERSION

TEXT = "동네 추천해줘"
FOUND = Intent(task=TaskName.FIND_NOTICES, slots=[])


@pytest.fixture
def fresh_llm() -> Iterator[None]:
    """한 번 만든 모델을 기억하므로 테스트 앞뒤로 비운다."""
    get_intent_llm.cache_clear()
    yield
    get_intent_llm.cache_clear()


def test_prompt_is_the_evaluated_one() -> None:
    """평가한 프롬프트와 글자까지 같은지 본다. 고쳤다면 다시 평가하고 버전과 값을 함께 바꾼다."""
    digest = hashlib.sha256(INTENT_PROMPT.encode()).hexdigest()
    assert (INTENT_PROMPT_VERSION, digest) == (
        "v7",
        "e6bcb099d74db3957de1b147e2e4c114b4b50b4e0863cc12424bf6b6b6aa2b00",
    )


def test_extra_tasks_is_the_last_field() -> None:
    """모델은 칸을 차례로 채운다. slots 앞에 두면 말한 구를 빠뜨리는 일이 있었다(ai#30 비교)."""
    assert list(Intent.model_json_schema()["properties"]) == ["task", "slots", "extra_tasks"]


@pytest.mark.anyio
async def test_intent_llm_sends_prompt_and_text() -> None:
    """프롬프트와 사용자 문장을 나눠 보내고, 모델의 답을 그대로 돌려준다."""
    sent: list[Any] = []

    async def model(messages: Any) -> Intent:
        sent.extend(messages)
        return FOUND

    assert await make_intent_llm(RunnableLambda(model), 1)(TEXT) == FOUND
    assert sent == [("system", INTENT_PROMPT), ("human", TEXT)]


@pytest.mark.anyio
async def test_intent_llm_rejects_empty_answer() -> None:
    """답이 비면 예외를 낸다. 그래야 키워드로 넘어간다."""

    async def model(messages: Any) -> None:
        return None

    with pytest.raises(ValueError):
        await make_intent_llm(RunnableLambda(model), 1)(TEXT)


@pytest.mark.usefixtures("fresh_llm")
@pytest.mark.parametrize("key, connected", [("", False), ("fake-key", True)])
def test_get_intent_llm_needs_key(
    monkeypatch: pytest.MonkeyPatch, key: str, connected: bool
) -> None:
    """키가 없으면 None이다. 환경 변수가 .env보다 먼저라 실제 키는 쓰지 않는다."""
    monkeypatch.setenv("AGENT_GOOGLE_API_KEY", key)
    assert (get_intent_llm() is not None) == connected


@pytest.mark.usefixtures("fresh_llm")
def test_get_intent_llm_ignores_old_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """옛 공용 키만 있으면 연결하지 않는다. 도메인별 사용량이 섞이지 않게 한다."""
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-key")
    monkeypatch.setenv("AGENT_GOOGLE_API_KEY", "")
    assert get_intent_llm() is None


def test_prod_requires_intent_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """운영에서 키가 없으면 앱 시작을 막는다."""
    monkeypatch.setattr(intent_llm, "get_settings", lambda: SimpleNamespace(app_env="prod"))
    monkeypatch.setenv("AGENT_GOOGLE_API_KEY", "")
    with pytest.raises(RuntimeError, match="AGENT_GOOGLE_API_KEY"):
        require_intent_key_in_prod()


@pytest.mark.parametrize("app_env, key", [("prod", "fake-key"), ("local", "")])
def test_intent_key_check_passes(monkeypatch: pytest.MonkeyPatch, app_env: str, key: str) -> None:
    """운영에 키가 있거나, 운영이 아니면 막지 않는다."""
    monkeypatch.setattr(intent_llm, "get_settings", lambda: SimpleNamespace(app_env=app_env))
    monkeypatch.setenv("AGENT_GOOGLE_API_KEY", key)
    require_intent_key_in_prod()  # 예외 없음


@pytest.mark.anyio
async def test_slow_llm_falls_back_to_keywords() -> None:
    """시간 제한을 넘기면 키워드로 분류한다."""

    async def slow_model(messages: Any) -> Intent:
        await asyncio.sleep(1)
        return FOUND

    llm = make_intent_llm(RunnableLambda(slow_model), 0.01)
    intent = await extract_intent(TEXT, llm)

    assert intent.task == TaskName.RECOMMEND_REGIONS
