"""턴 하나에서 부른 LLM·임베딩과 문서 검색의 기록. (Part: 공통 / 담당: 소민)

토큰, 시간, 실패 원인, 검색 품질을 모아 턴 trace에 넣는다(Refs #33, #69).
질문과 답, 찾은 문단의 원문은 담지 않는다.
start_llm_log()를 부른 턴 안에서만 모인다. 턴 밖(평가, 테스트)에서 부르면 아무것도 하지 않는다.
"""

from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from google.genai.errors import APIError
from ulid import ULID

LogDomain = Literal["agent", "housing", "policy", "contract"]
CallKind = Literal["LLM", "EMBEDDING"]


@dataclass
class LLMLog:
    calls: list[dict[str, Any]] = field(default_factory=list)
    searches: list[dict[str, Any]] = field(default_factory=list)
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
    domain: LogDomain,
    kind: CallKind,
    operation: str,
    model: str,
    latency_ms: int,
    usage: dict[str, Any] | None,
    error_type: str | None,
    attempt: int | None = 1,
    input_chars: int | None = None,
) -> None:
    """LLM·임베딩 호출 한 번을 적는다. 모르는 토큰 수는 0이 아니라 null이다.

    시간 초과나 취소는 제공사가 과금했을 수 있어, 0으로 적으면 비용을 적게 계산한다.
    임베딩은 usage에 {"input_tokens": 토큰 수}만 넘긴다. Gemini 임베딩 응답에는 토큰 수가
    없어(2027-01-01 확인) input_chars에 보낸 글자 수를 함께 넘긴다. 비용은 이것으로 추정한다.
    attempt는 몇 번째 시도인지다. 안에서 재시도해 횟수를 모르면 None을 넘긴다.
    """
    log = _current.get()
    if log is None:
        return
    usage = usage or {}
    log.calls.append(
        {
            "callId": f"llm_{ULID()}",
            "attempt": attempt,
            "domain": domain,
            "kind": kind,
            "operation": operation,
            "provider": "google",
            "model": model,
            "inputTokens": usage.get("input_tokens"),
            "inputChars": input_chars,
            "outputTokens": usage.get("output_tokens"),
            "cachedInputTokens": (usage.get("input_token_details") or {}).get("cache_read"),
            "reasoningTokens": (usage.get("output_token_details") or {}).get("reasoning"),
            "latencyMs": latency_ms,
            "status": "ERROR" if error_type else "OK",
            "errorType": error_type,
        }
    )


@dataclass(frozen=True)
class SearchHit:
    """찾은 문단 하나의 위치. 답변이 틀렸을 때 검색 탓인지 LLM 탓인지 가르려고 남긴다.

    내용은 담지 않는다. 위치만 있으면 DB에서 그 문단을 다시 찾을 수 있다.
    """

    source_id: str  # 문서 ID. 청크 ID는 다시 적재하면 바뀌어 쓰지 않는다
    page: int | None
    clause: str | None
    score: float
    returned: bool  # Tool이 돌려준 문단인지. 점수가 낮거나 앞 문단에 붙어 나왔으면 False


def record_search(
    *,
    domain: LogDomain,
    operation: str,
    scores: Sequence[float],
    source_ids: Sequence[str],
    hits: Sequence[SearchHit] | None = None,
) -> None:
    """문서 검색 한 번의 품질을 적는다. 찾은 것이 없어도 부른다(0건도 품질이다).

    scores는 찾은 문단마다 하나씩이다. source_ids에는 문서 ID만 넘긴다. 제목과 내용은 넘기지 않는다.
    hits를 넘기면 찾은 문단마다 위치를 검색 순위대로 남긴다. 넘기지 않으면 hits 칸이 생기지 않는다.
    """
    log = _current.get()
    if log is None:
        return
    search: dict[str, Any] = {
        "domain": domain,
        "operation": operation,
        "count": len(scores),
        "topScore": round(max(scores), 4) if scores else None,
        # 한 문서에서 여러 문단을 찾을 수 있다. 순서는 지키고 중복만 뺀다
        "sourceIds": list(dict.fromkeys(source_ids)),
    }
    if hits is not None:
        search["hits"] = [
            {
                "sourceId": hit.source_id,
                "page": hit.page,
                "clause": hit.clause,
                "score": round(hit.score, 4),
                "returned": hit.returned,
            }
            for hit in hits
        ]
    log.searches.append(search)


def classify_error(error: BaseException) -> str:
    """LLM 실패를 정해진 원인 이름으로 바꾼다. 오류 문구는 돌려주지 않는다(질문이 섞일 수 있다)."""
    cause: BaseException | None = error
    while cause is not None:
        # langchain이 제공사 오류를 감싸므로 안쪽 원인까지 본다
        if isinstance(cause, APIError):
            return classify_status(cause.code, str(cause.details))
        if isinstance(cause, (TimeoutError, httpx.TimeoutException)):
            return "TIMEOUT"
        cause = cause.__cause__
    # 답이 비었거나 형식이 다르다. pydantic·langchain의 형식 오류도 ValueError다
    return "INVALID_OUTPUT" if isinstance(error, ValueError) else "UNKNOWN"


def classify_status(code: int | None, details: str = "") -> str:
    """HTTP 상태 코드를 원인 이름으로 바꾼다. details는 틀린 키인지 볼 때만 쓰고 남기지 않는다."""
    # 틀린 키는 401이 아니라 400(API_KEY_INVALID)으로 온다
    if code in (401, 403) or "API_KEY_INVALID" in details:
        return "AUTH"
    if code == 429:
        return "RATE_LIMITED"
    if code is not None and code >= 500:
        return "UPSTREAM_5XX"
    return "UNKNOWN"
