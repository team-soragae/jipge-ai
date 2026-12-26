"""등기부 문서 테스트 공통 준비물. Valkey 대신 메모리 저장소를 쓴다."""

from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.domains.contract.config import ContractSettings
from app.domains.contract.document import crypto
from app.domains.contract.document import router as document_router

TEST_KEY = Fernet.generate_key().decode()  # 테스트마다 새로 만든 키. 실제 키가 아니다


@pytest.fixture(autouse=True)
def document_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """암호화 키를 테스트용으로 넣는다. 내 .env의 실제 값은 읽지 않는다."""
    settings = ContractSettings(_env_file=None, document_key=SecretStr(TEST_KEY))
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)
    return TEST_KEY


class FakeValkey:
    """테스트용 메모리 Valkey. 문서 저장소가 쓰는 get·set만 흉내 낸다(만료 시간은 다루지 않는다)."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        xx: bool = False,
        keepttl: bool = False,
    ) -> bool | None:
        if xx and key not in self.data:
            return None  # 있을 때만 쓰기: 키가 없으면 만들지 않는다
        self.data[key] = value
        return True


@pytest.fixture
def valkey(monkeypatch: pytest.MonkeyPatch) -> FakeValkey:
    """가짜 Valkey. 저장소 함수에는 직접 넘기고, API 테스트에서는 라우터가 꺼내는 연결을 바꾼다."""
    fake = FakeValkey()
    monkeypatch.setattr(document_router, "get_valkey", lambda: fake)
    return fake


@pytest.fixture
def upload_input() -> dict[str, Any]:
    """업로드 입력값 (합성)."""
    return {
        "address": "서울 마포구 월드컵로 999",
        "deposit": 300_000_000,
        "addressCode": {"admCd": "1144012700", "mtYn": "0", "bun": "0999", "ji": "0000"},
        "dong": "101",
        "ho": "1203",
    }
