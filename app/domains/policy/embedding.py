"""공고문 임베딩. (ai #53, 담당: 용현)

기본은 OpenAI `text-embedding-3-small`(docs #67)이다. 비교 실험을 위해 Gemini
`gemini-embedding-001`(무료 등급·유료 등급)도 고를 수 있다. 셋 다 1536차원으로 받는다.
적재와 검색은 반드시 같은 공급자·모델을 써야 한다(모델을 바꾸면 전체를 다시 임베딩).

유료 호출이므로 실행 전에 비용을 확인받는다. 단가(1M 토큰당, 2026-12 확인):
- OpenAI text-embedding-3-small: $0.02
- Gemini gemini-embedding-001 유료 등급: $0.15
- Gemini gemini-embedding-001 무료 등급: $0 (한도 있음, 보낸 데이터가 제품 개선에 쓰일 수 있음)

SDK 클라이언트는 호출하는 쪽(배치·Tool)이 만들어 넘긴다. 테스트에서는 가짜 클라이언트를 넣는다.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol

from app.domains.policy.models import EMBEDDING_DIM

logger = logging.getLogger(__name__)

BATCH_SIZE = 100  # 한 요청에 보낼 입력 수 (OpenAI 2048개, Gemini 100개 한도 안쪽)
RETRY_WAITS_SEC = (15, 30, 60, 60)  # 한도 초과(429) 때 기다릴 시간. 무료 등급 분당 한도 대비

EmbedKind = Literal["document", "query"]


class EmbeddingProvider(StrEnum):
    OPENAI = "openai"
    GEMINI_FREE = "gemini-free"
    GEMINI_PAID = "gemini-paid"


@dataclass(frozen=True)
class ProviderSpec:
    model: str
    price_per_1m_usd: float


PROVIDERS: dict[EmbeddingProvider, ProviderSpec] = {
    EmbeddingProvider.OPENAI: ProviderSpec("text-embedding-3-small", 0.02),
    EmbeddingProvider.GEMINI_FREE: ProviderSpec("gemini-embedding-001", 0.0),
    EmbeddingProvider.GEMINI_PAID: ProviderSpec("gemini-embedding-001", 0.15),
}


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    # API가 알려 준 토큰 수 합계. 응답에 사용량이 없으면 None(측정 불가)
    total_tokens: int | None
    price_per_1m_usd: float

    @property
    def cost_usd(self) -> float | None:
        if self.total_tokens is None:
            return None
        return self.total_tokens * self.price_per_1m_usd / 1_000_000


class Embedder(Protocol):
    provider: EmbeddingProvider

    @property
    def model(self) -> str: ...

    async def embed(self, texts: Sequence[str], *, kind: EmbedKind) -> EmbeddingResult: ...


def embedding_input(source_title: str, clause: str | None, content: str) -> str:
    """임베딩에 넣을 글. 문서명·조항을 앞에 붙여 짧은 청크도 맥락을 갖게 한다."""
    head = f"{source_title} | {clause}" if clause else source_title
    return f"{head}\n{content}"


def _is_rate_limited(exc: Exception) -> bool:
    return getattr(exc, "code", None) == 429 or getattr(exc, "status_code", None) == 429


async def _with_retry(call: Callable[[], Awaitable[Any]], waits: Sequence[float]) -> Any:
    for wait in [*waits, None]:
        try:
            return await call()
        except Exception as exc:
            if wait is None or not _is_rate_limited(exc):
                raise
            logger.warning("임베딩 API 한도 초과(429). %s초 뒤 다시 시도", wait)
            await asyncio.sleep(wait)
    raise AssertionError("unreachable")


def _check(vectors: list[list[float]], expected: int) -> None:
    if len(vectors) != expected:
        raise ValueError(f"임베딩 개수가 다르다: 보냄 {expected}, 받음 {len(vectors)}")
    for v in vectors:
        if len(v) != EMBEDDING_DIM:
            raise ValueError(f"임베딩 차원이 {EMBEDDING_DIM}이 아니다: {len(v)}")


class _BaseEmbedder:
    provider: EmbeddingProvider

    def __init__(
        self,
        client: Any,
        provider: EmbeddingProvider,
        *,
        batch_size: int = BATCH_SIZE,
        retry_waits: Sequence[float] = RETRY_WAITS_SEC,
    ) -> None:
        self.client = client
        self.provider = provider
        self.batch_size = batch_size
        self.retry_waits = retry_waits

    @property
    def model(self) -> str:
        return PROVIDERS[self.provider].model

    async def _embed_batch(
        self, batch: list[str], kind: EmbedKind
    ) -> tuple[list[list[float]], int | None]:
        raise NotImplementedError

    async def embed(self, texts: Sequence[str], *, kind: EmbedKind) -> EmbeddingResult:
        vectors: list[list[float]] = []
        tokens: int | None = 0
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            got, used = await _with_retry(
                lambda b=batch: self._embed_batch(b, kind), self.retry_waits
            )
            _check(got, len(batch))
            vectors += got
            tokens = None if tokens is None or used is None else tokens + used
        return EmbeddingResult(vectors, tokens, PROVIDERS[self.provider].price_per_1m_usd)


class OpenAIEmbedder(_BaseEmbedder):
    """`openai.AsyncOpenAI` 클라이언트를 받는다. 문서·질문 구분이 없다."""

    def __init__(self, client: Any, **kwargs: Any) -> None:
        super().__init__(client, EmbeddingProvider.OPENAI, **kwargs)

    async def _embed_batch(
        self, batch: list[str], kind: EmbedKind
    ) -> tuple[list[list[float]], int | None]:
        resp = await self.client.embeddings.create(model=self.model, input=batch)
        rows = sorted(resp.data, key=lambda d: d.index)
        return [list(r.embedding) for r in rows], resp.usage.total_tokens


class GeminiEmbedder(_BaseEmbedder):
    """`google.genai.Client`를 받는다.

    문서는 RETRIEVAL_DOCUMENT, 질문은 RETRIEVAL_QUERY로 보낸다.
    """

    def __init__(self, client: Any, *, paid: bool, **kwargs: Any) -> None:
        provider = EmbeddingProvider.GEMINI_PAID if paid else EmbeddingProvider.GEMINI_FREE
        super().__init__(client, provider, **kwargs)

    async def _embed_batch(
        self, batch: list[str], kind: EmbedKind
    ) -> tuple[list[list[float]], int | None]:
        config = {
            "task_type": "RETRIEVAL_DOCUMENT" if kind == "document" else "RETRIEVAL_QUERY",
            "output_dimensionality": EMBEDDING_DIM,
        }
        resp = await self.client.aio.models.embed_content(
            model=self.model, contents=batch, config=config
        )
        vectors = [list(e.values) for e in resp.embeddings]
        return vectors, _gemini_tokens(resp)


def _gemini_tokens(resp: Any) -> int | None:
    """응답의 토큰 수. usage_metadata → 임베딩별 statistics 순으로 찾고, 없으면 None."""
    usage = getattr(resp, "usage_metadata", None)
    for name in ("prompt_token_count", "total_token_count"):
        value = getattr(usage, name, None) if usage is not None else None
        if value:
            return int(value)
    counts = [getattr(getattr(e, "statistics", None), "token_count", None) for e in resp.embeddings]
    if counts and all(c is not None for c in counts):
        return int(sum(counts))
    return None


def make_embedder(provider: EmbeddingProvider) -> Embedder:
    """환경 변수의 키로 실제 SDK 클라이언트를 만든다. 키가 없으면 RuntimeError."""
    from app.domains.policy.config import get_policy_settings

    settings = get_policy_settings()
    if provider is EmbeddingProvider.OPENAI:
        key = settings.openai_api_key
        name = "POLICY_OPENAI_API_KEY"
    elif provider is EmbeddingProvider.GEMINI_FREE:
        key = settings.gemini_free_api_key
        name = "POLICY_GEMINI_FREE_API_KEY"
    else:
        key = settings.gemini_paid_api_key
        name = "POLICY_GEMINI_PAID_API_KEY"
    if key is None:
        raise RuntimeError(f".env에 {name}가 없다")

    if provider is EmbeddingProvider.OPENAI:
        from openai import AsyncOpenAI

        return OpenAIEmbedder(AsyncOpenAI(api_key=key.get_secret_value()))
    from google import genai

    client = genai.Client(api_key=key.get_secret_value())
    return GeminiEmbedder(client, paid=provider is EmbeddingProvider.GEMINI_PAID)
