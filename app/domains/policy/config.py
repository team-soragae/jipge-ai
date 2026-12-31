"""정책 도메인 전용 환경 변수. (담당: 용현)

.env 예: GOOGLE_API_KEY=...
"""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class PolicySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="POLICY_", extra="ignore")

    # 공고문 임베딩(Gemini gemini-embedding-001) 키. 유료 호출이다.
    # 팀이 함께 쓰는 키라 POLICY_ 접두사 없이 GOOGLE_API_KEY를 읽는다(계약 도메인과 같음)
    google_api_key: SecretStr | None = Field(default=None, validation_alias="GOOGLE_API_KEY")


@lru_cache
def get_policy_settings() -> PolicySettings:
    return PolicySettings()
