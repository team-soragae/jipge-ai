"""등기부 임시 저장값 암호화. (ai #61, 담당: 화영)

추출값(주소·소유자 이름 등)을 Valkey에 넣기 전에 암호화하고, 꺼낼 때 복호화한다.
Valkey는 AOF가 켜져 있어 지운 값도 디스크 파일에 한동안 남는데,
암호문이면 읽을 수 없다(설계서 11.1절).

- 방식: Fernet(AES-128-CBC + HMAC-SHA256). 키는 환경 변수 CONTRACT_DOCUMENT_KEY
- 키가 없거나 형식이 틀리면 평문으로 저장하지 않고 요청을 거절한다(503)
- 운영(APP_ENV=prod)에서는 키가 없으면 앱이 시작되지 않는다(require_key_in_prod)
- 키 순환은 하지 않는다. 값이 최대 1시간만 남아서, 키를 바꾸면 진행 중인 서류만 다시 올리면 된다

키 만들기:
    uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

import logging

# Fernet: 데이터 암호화 및 복호화 기능 제공
# InvalidToken: 복호화 실패 또는 유효하지 않은 토큰 발생 시 사용하는 예외 클래스
from cryptography.fernet import Fernet, InvalidToken
from fastapi import status

from app.core.config import get_settings
from app.core.exceptions import JipgeError
from app.domains.contract.config import get_contract_settings

logger = logging.getLogger(__name__)


class DocumentKeyMissingError(JipgeError):
    """암호화 키가 없거나 틀려서 서류를 다룰 수 없을 때. 키 값은 메시지·로그에 넣지 않는다."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "SERVICE_UNAVAILABLE"
    message = "지금은 서류를 처리할 수 없어요. 잠시 후 다시 시도해 주세요."


class UndecryptableError(Exception):
    """복호화 실패. 키가 바뀌었거나 값이 손상됐을 때. 저장소는 만료와 같이 다룬다."""


def _cipher() -> Fernet:
    """Fernet 암호화 객체 생성"""
    key = get_contract_settings().document_key
    if key is None or not key.get_secret_value():
        logger.error("CONTRACT_DOCUMENT_KEY가 없어 등기부를 저장할 수 없음")
        raise DocumentKeyMissingError()
    try:
        return Fernet(key.get_secret_value())
    except ValueError as exc:
        logger.error("CONTRACT_DOCUMENT_KEY 형식이 틀림(Fernet 키가 아님)")
        raise DocumentKeyMissingError() from exc


def encrypt(plain: str) -> str:
    """데이터 암호화

    Fernet은 바이트 데이터를 입력받기 때문에
    일반 문자열을 바이트로 변환한 후 암호화하고,
    암호화된 바이트 데이터를 문자열 형태로 변환하여 반환한다.
    """
    return _cipher().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    """데이터 복호화"""
    try:
        return _cipher().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise UndecryptableError() from exc


def require_key_in_prod() -> None:
    """운영에서 키가 없거나 틀리면 앱을 시작하지 않는다. 라우터를 불러올 때(앱 시작 시) 부른다."""
    if get_settings().app_env != "prod":
        return
    try:
        _cipher()
    except DocumentKeyMissingError as exc:
        raise RuntimeError("운영 환경에 CONTRACT_DOCUMENT_KEY가 없거나 형식이 틀립니다") from exc
