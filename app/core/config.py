"""환경 변수 기반 애플리케이션 설정.

- 값은 OS 환경 변수 > `.env` 파일 > 기본값 순서로 결정됩니다.
- 비밀 값(API Key 등)은 반드시 `SecretStr`로 선언하고 기본값을 두지 않습니다.
- 도메인 전용 설정은 이 파일에 추가하지 말고 `app/domains/<도메인>/config.py`에서
  `env_prefix`(예: `HOUSING_`)를 지정한 별도 Settings 클래스로 관리합니다.
  (README의 "도메인 전용 환경 변수" 참고)
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "jipge-ai"
    app_env: Literal["local", "dev", "prod"] = "local"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


@lru_cache
def get_settings() -> Settings:
    """설정 싱글턴. 테스트에서는 `get_settings.cache_clear()`로 초기화합니다."""
    return Settings()
