"""정책 도메인 전용 환경 변수. (담당: 용현)

.env 예: POLICY_GOOGLE_API_KEY=...
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class PolicySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="POLICY_", extra="ignore")

    # 공고문 임베딩(Gemini gemini-embedding-001) 키. 유료 호출이다.
    # 도메인별 사용량을 나눠 보려고 정책 전용 이름을 쓴다(jipge-ai #160): POLICY_GOOGLE_API_KEY
    google_api_key: SecretStr | None = None


@lru_cache
def get_policy_settings() -> PolicySettings:
    return PolicySettings()
