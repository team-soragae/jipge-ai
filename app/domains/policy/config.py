"""정책 도메인 전용 환경 변수. (담당: 용현)

.env 예: POLICY_OPENAI_API_KEY=sk-...
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class PolicySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="POLICY_", extra="ignore")

    # 공고문 임베딩 API Key. 모두 유료(또는 무료 등급 한도) 호출이다
    openai_api_key: SecretStr | None = None  # text-embedding-3-small (docs #67 기본)
    # gemini-embedding-001. 무료·유료는 키가 속한 Google Cloud 프로젝트의 결제 설정으로 갈린다
    gemini_free_api_key: SecretStr | None = None  # 결제를 켜지 않은 프로젝트(무료 등급)
    gemini_paid_api_key: SecretStr | None = None  # 결제를 켠 프로젝트(유료 등급)


@lru_cache
def get_policy_settings() -> PolicySettings:
    return PolicySettings()
