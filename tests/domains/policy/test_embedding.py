"""공고문 임베딩 테스트. (ai #53, REQ-035)

실제 Gemini를 부르지 않고 가짜 클라이언트를 쓴다.
"""

from types import SimpleNamespace

import pytest

from app.domains.policy.embedding import (
    PROVIDERS,
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbedder,
    embedding_input,
    make_embedder,
)
from app.domains.policy.models import EMBEDDING_DIM, EMBEDDING_MODEL


# ---------------------------------------------------------------------------
# 가짜 클라이언트
# ---------------------------------------------------------------------------
class RateLimited(Exception):
    code = 429


class FakeGeminiModels:
    def __init__(
        self, *, usage: int | None = 7, fail_times: int = 0, dim: int | None = None
    ) -> None:
        self.calls: list[dict] = []
        self.usage = usage
        self.fail_times = fail_times
        self.dim = dim

    async def embed_content(self, *, model: str, contents: list[str], config: dict):
        if self.fail_times:
            self.fail_times -= 1
            raise RateLimited("429 RESOURCE_EXHAUSTED")
        self.calls.append({"model": model, "contents": contents, "config": config})
        dim = self.dim or config["output_dimensionality"]
        embeddings = [
            SimpleNamespace(values=[float(len(text))] * dim, statistics=None) for text in contents
        ]
        usage = None if self.usage is None else SimpleNamespace(prompt_token_count=self.usage)
        return SimpleNamespace(embeddings=embeddings, usage_metadata=usage)


class FakeGemini:
    def __init__(self, **kwargs) -> None:
        self.aio = SimpleNamespace(models=FakeGeminiModels(**kwargs))


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "task_type"), [("document", "RETRIEVAL_DOCUMENT"), ("query", "RETRIEVAL_QUERY")]
)
async def test_gemini_sends_task_type_and_1536_dimension(kind: str, task_type: str) -> None:
    client = FakeGemini()
    result = await GeminiEmbedder(client).embed(["a", "b"], kind=kind)

    call = client.aio.models.calls[0]
    assert call["model"] == "gemini-embedding-001"
    assert call["config"] == {"task_type": task_type, "output_dimensionality": EMBEDDING_DIM}
    assert len(result.vectors) == 2
    assert result.total_tokens == 7


@pytest.mark.anyio
async def test_batches_keep_order_and_sum_usage() -> None:
    client = FakeGemini(usage=10)
    embedder = GeminiEmbedder(client, batch_size=2)
    result = await embedder.embed(["가" * n for n in range(1, 6)], kind="document")

    assert [len(c["contents"]) for c in client.aio.models.calls] == [2, 2, 1]
    assert [v[0] for v in result.vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert result.total_tokens == 30
    assert result.cost_usd == pytest.approx(30 * 0.15 / 1_000_000)


@pytest.mark.anyio
async def test_cost_uses_paid_price() -> None:
    result = await GeminiEmbedder(FakeGemini(usage=1_000_000)).embed(["a"], kind="query")
    assert result.cost_usd == pytest.approx(0.15)


@pytest.mark.anyio
async def test_rejects_wrong_dimension() -> None:
    with pytest.raises(ValueError, match="차원"):
        await GeminiEmbedder(FakeGemini(dim=3)).embed(["a"], kind="document")


@pytest.mark.anyio
async def test_no_input_makes_no_call() -> None:
    client = FakeGemini()
    result = await GeminiEmbedder(client).embed([], kind="document")
    assert result.vectors == []
    assert result.total_tokens == 0
    assert client.aio.models.calls == []


@pytest.mark.anyio
async def test_gemini_without_usage_reports_unmeasurable() -> None:
    result = await GeminiEmbedder(FakeGemini(usage=None)).embed(["a"], kind="query")
    assert result.total_tokens is None
    assert result.cost_usd is None


@pytest.mark.anyio
async def test_rate_limit_is_retried() -> None:
    client = FakeGemini(fail_times=2)
    embedder = GeminiEmbedder(client, retry_waits=(0, 0, 0))
    result = await embedder.embed(["a"], kind="document")
    assert len(result.vectors) == 1
    assert len(client.aio.models.calls) == 1


@pytest.mark.anyio
async def test_rate_limit_gives_up_after_retries() -> None:
    embedder = GeminiEmbedder(FakeGemini(fail_times=5), retry_waits=(0, 0))
    with pytest.raises(RateLimited):
        await embedder.embed(["a"], kind="document")


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def test_provider_is_gemini_with_paid_price() -> None:
    assert list(PROVIDERS) == [EmbeddingProvider.GEMINI]
    assert PROVIDERS[EmbeddingProvider.GEMINI].model == EMBEDDING_MODEL == "gemini-embedding-001"
    assert PROVIDERS[EmbeddingProvider.GEMINI].price_per_1m_usd == 0.15


def test_cost_is_none_when_tokens_unknown() -> None:
    assert EmbeddingResult([], None, 0.15).cost_usd is None


def test_settings_read_policy_google_api_key(monkeypatch) -> None:
    from app.domains.policy.config import PolicySettings

    monkeypatch.setenv("POLICY_GOOGLE_API_KEY", "test-key")
    settings = PolicySettings(_env_file=None)
    assert settings.google_api_key is not None
    assert settings.google_api_key.get_secret_value() == "test-key"


def test_settings_ignore_old_shared_key(monkeypatch) -> None:
    from app.domains.policy.config import PolicySettings

    monkeypatch.delenv("POLICY_GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "old-shared-key")
    assert PolicySettings(_env_file=None).google_api_key is None


def test_make_embedder_without_key_raises(monkeypatch) -> None:
    from app.domains.policy.config import PolicySettings

    monkeypatch.delenv("POLICY_GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(
        "app.domains.policy.config.get_policy_settings",
        lambda: PolicySettings(_env_file=None),
    )
    with pytest.raises(RuntimeError, match="POLICY_GOOGLE_API_KEY"):
        make_embedder()


def test_embedding_input_prefixes_title_and_clause() -> None:
    assert embedding_input("공고", "1. 개요", "본문") == "공고 | 1. 개요\n본문"
    assert embedding_input("공고", None, "본문") == "공고\n본문"
