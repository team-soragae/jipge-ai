"""환경 변수 기반 애플리케이션 설정.

- 값은 OS 환경 변수 > `.env` 파일 > 기본값 순서로 결정됩니다.
- 비밀 값(API Key 등)은 반드시 `SecretStr`로 선언하고 기본값을 두지 않습니다.
- 도메인 전용 설정은 이 파일에 추가하지 말고 `app/domains/<도메인>/config.py`에서
  `env_prefix`(예: `HOUSING_`)를 지정한 별도 Settings 클래스로 관리합니다.
  (README의 "도메인 전용 환경 변수" 참고)
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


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

    # 어느 배포에서 나온 기록인지 구분한다. 턴 trace에 남긴다(ai#33). 비우면 null이다
    test_round: int | None = None  # 외부 테스트 회차
    app_version: str | None = None  # 배포한 이미지 태그

    @field_validator("test_round", "llm_enabled", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        """compose가 값이 없으면 빈 글자를 넘긴다. 그것 때문에 서버가 안 켜지면 안 된다."""
        return None if value == "" else value

    # 채팅에서 유료 LLM·임베딩을 부를지 정한다. 비우면 운영(prod)에서만 부른다
    llm_enabled: bool | None = None

    @property
    def llm_on(self) -> bool:
        """LLM·임베딩을 부르기 전에 확인하는 값. 데이터 적재 배치는 이 값을 보지 않는다."""
        return self.app_env == "prod" if self.llm_enabled is None else self.llm_enabled

    # PostgreSQL (jipge-infra Docker 기준, AI 전용 계정·스키마 jipge_ai)
    db_host: str = "localhost"
    db_port: int = 15432
    db_name: str = "jipge"
    db_user: str = "jipge_ai"
    db_password: SecretStr | None = None
    db_echo: bool = False  # True면 실행되는 SQL을 로그로 출력 (로컬 디버깅용)

    # Valkey
    valkey_host: str = "localhost"
    valkey_port: int = 16379
    valkey_password: SecretStr | None = None

    @property
    def database_url(self) -> URL:
        """SQLAlchemy async 접속 URL. 비밀번호는 문자열로 노출되지 않도록 URL 객체로 다룹니다."""
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.db_user,
            password=self.db_password.get_secret_value() if self.db_password else None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


@lru_cache
def get_settings() -> Settings:
    """설정 싱글턴. 테스트에서는 `get_settings.cache_clear()`로 초기화합니다."""
    return Settings()
