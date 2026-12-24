"""housing 도메인 전용 환경 변수. (담당: 혜빈)

값은 .env의 HOUSING_ 접두사 변수에서 읽는다. 이름 목록은 .env.example의 [추천] 섹션 참고.
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class HousingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="HOUSING_",
        extra="ignore",
    )

    # 공공데이터포털 인증키(Decoding 키). 국토부 전월세·매매 실거래가 API
    data_go_kr_api_key: SecretStr | None = None
    # 한국은행 ECOS Open API 인증키. 기준 금리(정기예금 평균 금리)
    ecos_api_key: SecretStr | None = None
    # 카카오 로컬 REST API 키. 직장 주소 → 좌표 (추천 통근 계산, ai #41)
    kakao_rest_api_key: SecretStr | None = None


@lru_cache
def get_housing_settings() -> HousingSettings:
    """설정 싱글턴. 테스트에서는 `get_housing_settings.cache_clear()`로 초기화한다."""
    return HousingSettings()
