"""법령 조항과 질문을 임베딩한다. (Gemini, 모델은 models.EMBEDDING_MODEL)"""

import asyncio
import time
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.llm_log import classify_error, classify_status, record_call
from app.domains.contract.config import get_contract_settings
from app.domains.contract.models import EMBEDDING_DIM, EMBEDDING_MODEL

# Gemini 임베딩 API의 주소
# batchEmbedContents: 여러 텍스트를 한 번의 API 요청으로 임베딩하는 엔드포인트
URL = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{EMBEDDING_MODEL}:batchEmbedContents"
)
TIMEOUT_SEC = 30.0  # 조항을 저장할 때 API 요청 최대 30초 대기
QUERY_TIMEOUT_SEC = 10.0  # 질문은 사용자가 기다리므로 10초 (공통 Tool 계약 9절)
BATCH_SIZE = 50  # 한 번의 API 요청에 최대 50개의 텍스트
# 저장할 때만 쓰는 재시도 대기(초)
RETRY_WAITS = (15.0, 30.0, 60.0)


class EmbeddingError(Exception):
    """임베딩 API 호출 실패. 메시지에 키나 질문 원문을 넣지 않는다.

    error_type은 사용량 기록에 남기는 원인 이름이다(app.core.llm_log).
    """

    def __init__(self, message: str, error_type: str = "UNKNOWN") -> None:
        super().__init__(message)
        self.error_type = error_type


async def embed_documents(texts: list[str], *, client: httpx.AsyncClient) -> list[list[float]]:
    """DB에 저장할 조항을 임베딩한다."""
    vectors = []
    for i in range(0, len(texts), BATCH_SIZE):
        batch = texts[i : i + BATCH_SIZE]
        got, _ = await _embed(
            client, _api_key(), batch, "RETRIEVAL_DOCUMENT", RETRY_WAITS, TIMEOUT_SEC
        )
        vectors += got
    return vectors


async def embed_query(question: str, *, client: httpx.AsyncClient) -> list[float]:
    """검색할 질문을 임베딩한다. 사용자가 기다리므로 재시도하지 않는다.

    사용량을 턴 trace에 남긴다(ai #69). 질문 원문은 넘기지 않는다.
    """
    if not get_settings().llm_on:
        raise EmbeddingError("LLM 스위치가 꺼져 있어 질문을 임베딩하지 않습니다.")
    key = _api_key()  # 키가 없으면 API를 부르지 않으므로 기록하지 않는다
    started = time.monotonic()
    tokens = error_type = None
    try:
        vectors, tokens = await _embed(
            client, key, [question], "RETRIEVAL_QUERY", (), QUERY_TIMEOUT_SEC
        )
        return vectors[0]
    except asyncio.CancelledError:  # 부른 쪽의 시간 제한에 걸렸다
        error_type = "CANCELLED"
        raise
    except Exception as e:
        error_type = e.error_type if isinstance(e, EmbeddingError) else classify_error(e)
        raise
    finally:
        record_call(
            domain="contract",
            kind="EMBEDDING",
            operation="embed_question",
            model=EMBEDDING_MODEL,
            latency_ms=round((time.monotonic() - started) * 1000),
            usage={"input_tokens": tokens},
            input_chars=len(question),
            error_type=error_type,
        )


def _api_key() -> str:
    key = get_contract_settings().google_api_key
    if key is None or not key.get_secret_value():
        raise EmbeddingError("CONTRACT_GOOGLE_API_KEY가 없습니다. .env를 확인하세요.")
    return key.get_secret_value()


async def _embed(
    client: httpx.AsyncClient,
    key: str,
    texts: list[str],
    task_type: str,
    waits: tuple[float, ...],
    timeout: float,
) -> tuple[list[list[float]], int | None]:
    """실제 임베딩 요청. (벡터, 토큰 수)를 돌려준다."""
    body = {
        "requests": [
            {
                "model": f"models/{EMBEDDING_MODEL}",
                "content": {"parts": [{"text": text}]},
                "taskType": task_type,
                "outputDimensionality": EMBEDDING_DIM,
            }
            for text in texts
        ]
    }
    headers = {"x-goog-api-key": key}
    for wait in (*waits, None):
        try:
            res = await client.post(URL, json=body, headers=headers, timeout=timeout)
        except httpx.RequestError as e:
            raise EmbeddingError(
                f"임베딩 API에 연결하지 못했습니다: {type(e).__name__}", classify_error(e)
            ) from None
        if wait is not None and res.status_code in (429, 500, 503):
            await asyncio.sleep(wait)
            continue
        break
    if res.status_code != 200:
        raise EmbeddingError(
            f"임베딩 API 오류: HTTP {res.status_code}", classify_status(res.status_code, res.text)
        )
    try:
        body = res.json()
        vectors = [e["values"] for e in body["embeddings"]]
    except (ValueError, KeyError, TypeError):
        raise EmbeddingError("임베딩 API 응답 형식이 다릅니다.", "INVALID_OUTPUT") from None
    if len(vectors) != len(texts) or any(len(v) != EMBEDDING_DIM for v in vectors):
        raise EmbeddingError("임베딩 개수나 차원이 요청과 다릅니다.", "INVALID_OUTPUT")
    return vectors, _token_count(body)


def _token_count(body: dict[str, Any]) -> int | None:
    """응답의 토큰 수. 없으면 0이 아니라 None이다(모르는 값)."""
    usage = body.get("usageMetadata")
    return usage.get("promptTokenCount") if isinstance(usage, dict) else None
