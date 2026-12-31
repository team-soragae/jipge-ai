"""턴 하나에서 부른 LLM의 기록. (Part: 에이전트 / 담당: 소민)

토큰, 시간, 실패 원인을 모아 턴 trace에 넣는다(Refs #33, #69). 질문과 답 원문은 담지 않는다.
start_llm_log()를 부른 턴 안에서만 모인다. 턴 밖(평가, 테스트)에서 부르면 아무것도 하지 않는다.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import httpx
from google.genai.errors import APIError
from ulid import ULID


@dataclass
class LLMLog:
    calls: list[dict[str, Any]] = field(default_factory=list)
    fallback_reason: str | None = None  # LLM 대신 키워드로 분류한 이유


# 동시에 실행되는 다른 턴의 기록과 섞이지 않게 턴마다 따로 갖는다
_current: ContextVar[LLMLog | None] = ContextVar("llm_log", default=None)


def start_llm_log() -> LLMLog:
    """이 턴의 기록을 새로 시작한다."""
    log = LLMLog()
    _current.set(log)
    return log


def record_fallback(reason: str) -> None:
    if log := _current.get():
        log.fallback_reason = reason


def record_call(
    *,
    operation: str,
    model: str,
    latency_ms: int,
    usage: dict[str, Any] | None,
    error_type: str | None,
) -> None:
    """LLM 호출 한 번을 적는다. 모르는 토큰 수는 0이 아니라 null이다.

    시간 초과나 취소는 제공사가 과금했을 수 있어, 0으로 적으면 비용을 적게 계산한다.
    """
    log = _current.get()
    if log is None:
        return
    usage = usage or {}
    log.calls.append(
        {
            "callId": f"llm_{ULID()}",
            "attempt": 1,  # 재시도하지 않는다
            "domain": "agent",
            "operation": operation,
            "provider": "google",
            "model": model,
            "inputTokens": usage.get("input_tokens"),
            "outputTokens": usage.get("output_tokens"),
            "cachedInputTokens": (usage.get("input_token_details") or {}).get("cache_read"),
            "reasoningTokens": (usage.get("output_token_details") or {}).get("reasoning"),
            "latencyMs": latency_ms,
            "status": "ERROR" if error_type else "OK",
            "errorType": error_type,
        }
    )


def classify_error(error: BaseException) -> str:
    """LLM 실패를 정해진 원인 이름으로 바꾼다. 오류 문구는 돌려주지 않는다(질문이 섞일 수 있다)."""
    cause: BaseException | None = error
    while cause is not None:
        # langchain이 제공사 오류를 감싸므로 안쪽 원인까지 본다
        if isinstance(cause, APIError):
            return _classify_status(cause)
        if isinstance(cause, (TimeoutError, httpx.TimeoutException)):
            return "TIMEOUT"
        cause = cause.__cause__
    # 답이 비었거나 형식이 다르다. pydantic·langchain의 형식 오류도 ValueError다
    return "INVALID_OUTPUT" if isinstance(error, ValueError) else "UNKNOWN"


def _classify_status(error: APIError) -> str:
    # 틀린 키는 401이 아니라 400(API_KEY_INVALID)으로 온다
    if error.code in (401, 403) or "API_KEY_INVALID" in str(error.details):
        return "AUTH"
    if error.code == 429:
        return "RATE_LIMITED"
    if error.code is not None and error.code >= 500:
        return "UPSTREAM_5XX"
    return "UNKNOWN"
