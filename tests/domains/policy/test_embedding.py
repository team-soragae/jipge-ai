"""공고문 임베딩 테스트. (ai #53, REQ-035)

실제 OpenAI·Gemini를 부르지 않고 가짜 클라이언트를 쓴다.
"""

from types import SimpleNamespace

import pytest

from app.domains.policy.embedding import (
    PROVIDERS,
    EmbeddingProvider,
    EmbeddingResult,
    GeminiEmbedder,
    OpenAIEmbedder,
    embedding_input,
    make_embedder,
)
from app.domains.policy.models import EMBEDDING_DIM, EMBEDDING_MODEL


# ---------------------------------------------------------------------------
# 가짜 클라이언트
# ---------------------------------------------------------------------------
class FakeOpenAIEmbeddings:
    def __init__(self, dim: int = EMBEDDING_DIM, reverse: bool = False) -> None:
        self.calls: list[dict] = []
        self.dim = dim
        self.reverse = reverse

    async def create(self, *, model: str, input: list[str]):
        self.calls.append({"model": model, "input": input})
        data = [
            SimpleNamespace(index=i, embedding=[float(len(text))] * self.dim)
            for i, text in enumerate(input)
        ]
        if self.reverse:
            data.reverse()
        return SimpleNamespace(data=data, usage=SimpleNamespace(total_tokens=10 * len(input)))


class FakeOpenAI:
    def __init__(self, **kwargs) -> None:
        self.embeddings = FakeOpenAIEmbeddings(**kwargs)


class RateLimited(Exception):
    code = 429


class FakeGeminiModels:
    def __init__(self, *, usage: int | None = 7, fail_times: int = 0) -> None:
        self.calls: list[dict] = []
        self.usage = usage
        self.fail_times = fail_times

    async def embed_content(self, *, model: str, contents: list[str], config: dict):
        if self.fail_times:
            self.fail_times -= 1
            raise RateLimited("429 RESOURCE_EXHAUSTED")
        self.calls.append({"model": model, "contents": contents, "config": config})
        dim = config["output_dimensionality"]
        embeddings = [SimpleNamespace(values=[1.0] * dim, statistics=None) for _ in contents]
        usage = None if self.usage is None else SimpleNamespace(prompt_token_count=self.usage)
        return SimpleNamespace(embeddings=embeddings, usage_metadata=usage)


class FakeGemini:
    def __init__(self, **kwargs) -> None:
        self.aio = SimpleNamespace(models=FakeGeminiModels(**kwargs))


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_openai_batches_and_sums_usage() -> None:
    client = FakeOpenAI()
    embedder = OpenAIEmbedder(client, batch_size=2)
    result = await embedder.embed(["가" * n for n in range(1, 6)], kind="document")

    assert [len(c["input"]) for c in client.embeddings.calls] == [2, 2, 1]
    assert all(c["model"] == EMBEDDING_MODEL for c in client.embeddings.calls)
    assert [v[0] for v in result.vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert result.total_tokens == 50
    assert result.cost_usd == pytest.approx(50 * 0.02 / 1_000_000)


@pytest.mark.anyio
async def test_openai_keeps_input_order_even_if_response_is_shuffled() -> None:
    result = await OpenAIEmbedder(FakeOpenAI(reverse=True)).embed(["a", "bb", "ccc"], kind="query")
    assert [v[0] for v in result.vectors] == [1.0, 2.0, 3.0]


@pytest.mark.anyio
async def test_rejects_wrong_dimension() -> None:
    with pytest.raises(ValueError, match="차원"):
        await OpenAIEmbedder(FakeOpenAI(dim=3)).embed(["a"], kind="document")


@pytest.mark.anyio
async def test_no_input_makes_no_call() -> None:
    client = FakeOpenAI()
    result = await OpenAIEmbedder(client).embed([], kind="document")
    assert result.vectors == []
    assert result.total_tokens == 0
    assert client.embeddings.calls == []


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "task_type"), [("document", "RETRIEVAL_DOCUMENT"), ("query", "RETRIEVAL_QUERY")]
)
async def test_gemini_sends_task_type_and_1536_dimension(kind: str, task_type: str) -> None:
    client = FakeGemini()
    result = await GeminiEmbedder(client, paid=True).embed(["a", "b"], kind=kind)

    call = client.aio.models.calls[0]
    assert call["model"] == "gemini-embedding-001"
    assert call["config"] == {"task_type": task_type, "output_dimensionality": EMBEDDING_DIM}
    assert len(result.vectors) == 2
    assert result.total_tokens == 7


@pytest.mark.anyio
async def test_gemini_free_tier_costs_zero_and_paid_uses_price() -> None:
    free = await GeminiEmbedder(FakeGemini(usage=1_000_000), paid=False).embed(["a"], kind="query")
    paid = await GeminiEmbedder(FakeGemini(usage=1_000_000), paid=True).embed(["a"], kind="query")
    assert free.cost_usd == 0
    assert paid.cost_usd == pytest.approx(0.15)


@pytest.mark.anyio
async def test_gemini_without_usage_reports_unmeasurable() -> None:
    result = await GeminiEmbedder(FakeGemini(usage=None), paid=True).embed(["a"], kind="query")
    assert result.total_tokens is None
    assert result.cost_usd is None


@pytest.mark.anyio
async def test_rate_limit_is_retried() -> None:
    client = FakeGemini(fail_times=2)
    embedder = GeminiEmbedder(client, paid=False, retry_waits=(0, 0, 0))
    result = await embedder.embed(["a"], kind="document")
    assert len(result.vectors) == 1
    assert len(client.aio.models.calls) == 1


@pytest.mark.anyio
async def test_rate_limit_gives_up_after_retries() -> None:
    embedder = GeminiEmbedder(FakeGemini(fail_times=5), paid=False, retry_waits=(0, 0))
    with pytest.raises(RateLimited):
        await embedder.embed(["a"], kind="document")


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def test_provider_prices() -> None:
    assert PROVIDERS[EmbeddingProvider.OPENAI].price_per_1m_usd == 0.02
    assert PROVIDERS[EmbeddingProvider.GEMINI_FREE].price_per_1m_usd == 0.0
    assert PROVIDERS[EmbeddingProvider.GEMINI_PAID].price_per_1m_usd == 0.15
    assert PROVIDERS[EmbeddingProvider.OPENAI].model == EMBEDDING_MODEL


def test_cost_is_none_when_tokens_unknown() -> None:
    assert EmbeddingResult([], None, 0.15).cost_usd is None


@pytest.mark.parametrize("provider", list(EmbeddingProvider))
def test_make_embedder_without_key_raises(provider, monkeypatch) -> None:
    from app.domains.policy.config import PolicySettings

    monkeypatch.setattr(
        "app.domains.policy.config.get_policy_settings",
        lambda: PolicySettings(_env_file=None),
    )
    for name in ("OPENAI", "GEMINI_FREE", "GEMINI_PAID"):
        monkeypatch.delenv(f"POLICY_{name}_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="POLICY_"):
        make_embedder(provider)


def test_embedding_input_prefixes_title_and_clause() -> None:
    assert embedding_input("공고", "1. 개요", "본문") == "공고 | 1. 개요\n본문"
    assert embedding_input("공고", None, "본문") == "공고\n본문"
