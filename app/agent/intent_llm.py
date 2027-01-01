"""의도·조건 추출에 쓰는 Gemini 연결. (Part: 에이전트 / 담당: 소민)

모델은 2026-12-29 비교셋 34문장으로 임시 선정했다(ai#23). 추론 설정과 시간 제한은 그때와 같다.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.agent.intent import Intent, IntentLLM
from app.agent.llm_limit import take_llm_call
from app.agent.prompts import INTENT_PROMPT
from app.core.config import get_settings
from app.core.llm_log import classify_error, record_call

logger = logging.getLogger(__name__)

INTENT_MODEL = "gemini-3.5-flash-lite"
INTENT_TIMEOUT_SECONDS = 10.0


class IntentLLMSettings(BaseSettings):
    """Agent 전용 키와 하루 호출 상한."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr | None = Field(default=None, validation_alias="AGENT_GOOGLE_API_KEY")
    # 외부 테스트 1단계 기준: 15명 × 하루 30회 + 여유. 0이면 LLM을 전혀 부르지 않는다
    daily_call_limit: int = Field(default=500, ge=0, validation_alias="AGENT_LLM_DAILY_CALL_LIMIT")

    @field_validator("daily_call_limit", mode="before")
    @classmethod
    def _empty_is_default(cls, value: object) -> object:
        """compose가 값이 없으면 빈 글자를 넘긴다. 이때는 기본값을 쓴다."""
        return cls.model_fields["daily_call_limit"].default if value == "" else value


def make_intent_llm(
    model: Runnable[Any, Any],
    timeout_seconds: float,
    before_call: Callable[[], Awaitable[None]] | None = None,
) -> IntentLLM:
    """모델을 "문장 → Intent" 함수로 감싼다. 실패하면 예외를 낸다. 토큰과 시간을 기록한다.

    before_call은 모델을 부르기 직전에 실행한다. 여기서 예외가 나면 모델을 부르지 않는다.
    """

    async def call(text: str) -> Intent:
        if before_call:
            await before_call()
        messages = [("system", INTENT_PROMPT), ("human", text)]
        usage = UsageMetadataCallbackHandler()  # 호출마다 새로 만든다. 다시 쓰면 토큰이 합쳐진다
        started = time.monotonic()
        error_type = None
        try:
            result = await asyncio.wait_for(
                model.ainvoke(messages, config={"callbacks": [usage]}), timeout_seconds
            )
            if not isinstance(result, Intent):  # 답이 비면 None이 온다
                raise ValueError("LLM 답이 Intent 형식이 아니다")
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
                operation="extract_intent",
                model=INTENT_MODEL,
                latency_ms=round((time.monotonic() - started) * 1000),
                usage=next(iter(usage.usage_metadata.values()), None),
                error_type=error_type,
            )

    return call


@lru_cache
def get_intent_llm() -> IntentLLM | None:
    """Gemini를 한 번만 만들어 다시 쓴다. 스위치가 꺼졌거나 키가 없으면 None(키워드로 분류)."""
    if not get_settings().llm_on:
        logger.info("LLM 스위치가 꺼져 있어 의도를 키워드로 분류한다")
        return None
    settings = IntentLLMSettings()
    key = settings.google_api_key
    if not key:
        logger.warning("AGENT_GOOGLE_API_KEY가 없어 의도를 키워드로 분류한다")
        return None
    model = ChatGoogleGenerativeAI(
        model=INTENT_MODEL,
        api_key=key,
        thinking_level="minimal",
        timeout=INTENT_TIMEOUT_SECONDS,
        # 다시 부르면 사용자가 더 기다린다. 바로 키워드로 넘어간다
        # 재시도를 넣을 때는 하루 호출 상한에도 세어지는지 확인한다
        max_retries=0,
    )
    return make_intent_llm(
        model.with_structured_output(Intent, method="json_schema"),
        INTENT_TIMEOUT_SECONDS,
        before_call=lambda: take_llm_call(settings.daily_call_limit),
    )


def require_intent_key_in_prod() -> None:
    """운영에서 키가 없으면 앱을 시작하지 않는다. 조용히 키워드 분류로 바뀌는 것을 막는다."""
    if get_settings().app_env != "prod":
        return
    if not IntentLLMSettings().google_api_key:
        raise RuntimeError("운영 환경에 AGENT_GOOGLE_API_KEY가 없습니다")
