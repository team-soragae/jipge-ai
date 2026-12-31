"""의도·조건 추출에 쓰는 Gemini 연결. (Part: 에이전트 / 담당: 소민)

모델은 2026-12-29 비교셋 34문장으로 임시 선정했다(ai#23). 추론 설정과 시간 제한은 그때와 같다.
"""

import asyncio
import logging
from functools import lru_cache
from typing import Any

from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.agent.intent import Intent, IntentLLM
from app.agent.prompts import INTENT_PROMPT
from app.core.config import get_settings

logger = logging.getLogger(__name__)

INTENT_MODEL = "gemini-3.5-flash-lite"
INTENT_TIMEOUT_SECONDS = 10.0


class IntentLLMSettings(BaseSettings):
    """Agent 전용 키를 쓴다."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr | None = Field(default=None, validation_alias="AGENT_GOOGLE_API_KEY")


def make_intent_llm(model: Runnable[Any, Any], timeout_seconds: float) -> IntentLLM:
    """모델을 "문장 → Intent" 함수로 감싼다. 실패하면 예외를 낸다."""

    async def call(text: str) -> Intent:
        messages = [("system", INTENT_PROMPT), ("human", text)]
        result = await asyncio.wait_for(model.ainvoke(messages), timeout_seconds)
        if not isinstance(result, Intent):  # 답이 비면 None이 온다
            raise ValueError("LLM 답이 Intent 형식이 아니다")
        return result

    return call


@lru_cache
def get_intent_llm() -> IntentLLM | None:
    """Gemini를 한 번만 만들어 다시 쓴다. 키가 없으면 None이고, 이때는 키워드로 분류한다."""
    key = IntentLLMSettings().google_api_key
    if not key:
        logger.warning("AGENT_GOOGLE_API_KEY가 없어 의도를 키워드로 분류한다")
        return None
    model = ChatGoogleGenerativeAI(
        model=INTENT_MODEL,
        api_key=key,
        thinking_level="minimal",
        timeout=INTENT_TIMEOUT_SECONDS,
        max_retries=0,  # 다시 부르면 사용자가 더 기다린다. 바로 키워드로 넘어간다
    )
    return make_intent_llm(
        model.with_structured_output(Intent, method="json_schema"), INTENT_TIMEOUT_SECONDS
    )


def require_intent_key_in_prod() -> None:
    """운영에서 키가 없으면 앱을 시작하지 않는다. 조용히 키워드 분류로 바뀌는 것을 막는다."""
    if get_settings().app_env != "prod":
        return
    if not IntentLLMSettings().google_api_key:
        raise RuntimeError("운영 환경에 AGENT_GOOGLE_API_KEY가 없습니다")
