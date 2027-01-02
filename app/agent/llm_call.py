"""모델을 한 번 부르고 토큰·시간·실패 원인을 기록한다. (Part: 에이전트 / 담당: 소민)"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.core.llm_log import classify_error, record_call


async def call_model[T: BaseModel](
    model: Runnable[Any, Any],
    messages: list[tuple[str, str]],
    output_type: type[T],
    *,
    model_name: str,
    operation: str,
    timeout_seconds: float,
    before_call: Callable[[], Awaitable[None]] | None = None,
    check: Callable[[T], None] | None = None,
) -> T:
    """답을 output_type으로 받는다. 실패하면 예외를 낸다.

    before_call은 모델을 부르기 직전에 실행한다. 여기서 예외가 나면 모델을 부르지 않는다.
    check는 받은 답을 검사한다. 쓸 수 없는 답이면 ValueError를 내고, INVALID_OUTPUT으로 기록된다.
    """
    if before_call:
        await before_call()
    usage = UsageMetadataCallbackHandler()  # 호출마다 새로 만든다. 다시 쓰면 토큰이 합쳐진다
    started = time.monotonic()
    error_type = None
    try:
        result = await asyncio.wait_for(
            model.ainvoke(messages, config={"callbacks": [usage]}), timeout_seconds
        )
        if not isinstance(result, output_type):  # 답이 비면 None이 온다
            raise ValueError(f"LLM 답이 {output_type.__name__} 형식이 아니다")
        if check:
            check(result)
        return result
    except asyncio.CancelledError:  # 턴 전체의 시간 제한에 걸렸다
        error_type = "CANCELLED"
        raise
    except Exception as exc:
        error_type = classify_error(exc)
        raise
    finally:
        record_call(
            domain="agent",
            kind="LLM",
            operation=operation,
            model=model_name,
            latency_ms=round((time.monotonic() - started) * 1000),
            usage=next(iter(usage.usage_metadata.values()), None),
            error_type=error_type,
        )
