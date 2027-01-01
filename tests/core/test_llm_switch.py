"""LLM 스위치(LLM_ENABLED) 테스트. 꺼져 있으면 유료 호출 세 곳이 모두 멈춘다.

실행(jipge-ai 폴더에서): uv run pytest tests/core/test_llm_switch.py -v
"""

from collections.abc import Iterator

import httpx
import pytest

from app.agent import intent_llm
from app.agent.intent import TaskName, extract_intent
from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalAPIError
from app.core.llm_log import start_llm_log
from app.domains.contract.law import embedding
from app.domains.policy import service
from app.domains.policy.schemas import PolicySearchRequest


@pytest.fixture
def switch_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """키는 있는데 스위치만 끈다."""
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.setenv("AGENT_GOOGLE_API_KEY", "fake-key")
    get_settings.cache_clear()
    intent_llm.get_intent_llm.cache_clear()
    yield
    intent_llm.get_intent_llm.cache_clear()


@pytest.mark.parametrize(
    "app_env, value, expected",
    [
        ("local", "", False),  # 비우면 배포에서만 켜진다
        ("dev", "", False),
        ("prod", "", True),
        ("local", "true", True),
        ("prod", "false", False),
    ],
)
def test_switch(monkeypatch: pytest.MonkeyPatch, app_env: str, value: str, expected: bool) -> None:
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("LLM_ENABLED", value)
    assert Settings(_env_file=None).llm_on is expected


def test_switch_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """변수 자체가 없어도 로컬에서는 꺼진다."""
    monkeypatch.delenv("LLM_ENABLED")
    monkeypatch.delenv("APP_ENV", raising=False)
    assert Settings(_env_file=None).llm_on is False


@pytest.mark.anyio
@pytest.mark.usefixtures("switch_off")
async def test_intent_uses_keywords_when_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gemini를 만들지 않고 키워드로 분류하며, 이유를 남긴다."""

    def must_not_build(**_: object) -> None:
        raise AssertionError("스위치가 꺼졌는데 Gemini를 만들었다")

    monkeypatch.setattr(intent_llm, "ChatGoogleGenerativeAI", must_not_build)
    log = start_llm_log()

    intent = await extract_intent("동네 추천해줘", intent_llm.get_intent_llm())

    assert intent.task == TaskName.RECOMMEND_REGIONS
    assert (log.fallback_reason, log.calls) == ("LLM_OFF", [])


@pytest.mark.anyio
@pytest.mark.usefixtures("switch_off")
async def test_notice_search_does_not_embed_when_off(monkeypatch: pytest.MonkeyPatch) -> None:
    def must_not_build() -> None:
        raise AssertionError("스위치가 꺼졌는데 임베딩을 준비했다")

    monkeypatch.setattr(service, "make_embedder", must_not_build)
    request = PolicySearchRequest(
        operation="SEARCH_PASSAGES",
        question="소득 기준이 뭐야?",
        execution_context={"evaluation_date": "2027-01-01"},
    )

    with pytest.raises(ExternalAPIError):
        await service.policy_search_notices(request)


@pytest.mark.anyio
@pytest.mark.usefixtures("switch_off")
async def test_law_query_does_not_embed_when_off() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(embedding.EmbeddingError, match="스위치"):
            await embedding.embed_query("질문", client=client)

    assert sent == []
