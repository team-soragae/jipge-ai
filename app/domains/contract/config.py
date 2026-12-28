"""계약(위험분석) 도메인 전용 환경 변수. (담당: 화영)

.env 예: CONTRACT_ADDR_API_KEY=...
"""

# 함수 실행 결과를 캐싱(저장)하기 위한 데코레이터
# 동일한 설정 객체를 반복해서 생성하지 않고 기존 객체를 재사용
from functools import lru_cache

# 민감한 문자열(API 인증키, 비밀번호 등)을 안전하게 관리하기 위한 타입
# 일반 문자열처럼 출력했을 때 실제 값이 노출되지 않도록 보호
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


# 계약(위험분석) 도메인에서 사용하는 환경 변수 설정 클래스
# BaseSettings를 상속받아 .env 파일의 환경 변수를 자동으로 읽어옵니다.
class ContractSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="CONTRACT_", extra="ignore")

    addr_api_key: SecretStr | None = None  # 도로명주소 API(juso.go.kr) 승인키
    data_go_kr_api_key: SecretStr | None = None  # 공공데이터포털 인증키. 건축물대장(건축HUB) API
    # 등기부 추출값 암호화 키(Fernet). Valkey AOF에 남아도 읽을 수 없게 한다(설계서 11.1절)
    # 로컬은 각자 만들어 쓰고, 운영 키는 인프라(혜빈)가 서버 .env에만 둔다
    document_key: SecretStr | None = None
    # 법령 임베딩(Gemini) 키. 팀이 함께 쓰는 키라 CONTRACT_ 접두사 없이 GOOGLE_API_KEY를 읽는다
    google_api_key: SecretStr | None = Field(default=None, validation_alias="GOOGLE_API_KEY")


@lru_cache  # 환경 설정 객체를 반복해서 생성하지 않도록 함수의 실행 결과를 캐싱
def get_contract_settings() -> ContractSettings:
    return ContractSettings()
