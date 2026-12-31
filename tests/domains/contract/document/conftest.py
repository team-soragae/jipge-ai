"""등기부 문서 테스트 공통 준비물. Valkey 대신 메모리 저장소를 쓴다."""

from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from redis.exceptions import WatchError

from app.domains.contract.building.building_resolver import STATUS_ERROR, ResolveResult
from app.domains.contract.config import ContractSettings
from app.domains.contract.document import crypto, service
from app.domains.contract.document import router as document_router
from app.domains.contract.document.registry_parser import Extraction
from app.domains.contract.risk import analysis
from app.tools.mock_results import load_mock_result

TEST_KEY = Fernet.generate_key().decode()  # 테스트마다 새로 만든 키. 실제 키가 아니다


@pytest.fixture(autouse=True)
def document_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """암호화 키를 테스트용으로 넣는다. 내 .env의 실제 값은 읽지 않는다."""
    settings = ContractSettings(_env_file=None, document_key=SecretStr(TEST_KEY))
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)
    return TEST_KEY


@pytest.fixture(autouse=True)
def no_building_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    """건축물대장을 실제로 부르지 않는다. 조회 실패로 두면 시세 표(DB)도 읽지 않는다."""

    async def unavailable(address: Any, *, dong: str | None, ho: str | None) -> ResolveResult:
        return ResolveResult(status=STATUS_ERROR)

    monkeypatch.setattr(analysis, "resolve_building", unavailable)


@pytest.fixture(autouse=True)
def fake_extract(monkeypatch: pytest.MonkeyPatch) -> None:
    """추출은 목업 값을 쓴다. PDF 읽기는 test_registry_pdf.py에서 따로 본다."""

    async def extract(content: bytes, file_type: str) -> Extraction:
        return Extraction(fields=load_mock_result("contract_registry_document")["fields"])

    monkeypatch.setattr(service, "extract_fields", extract)


class FakeValkey:
    """테스트용 메모리 Valkey. 문서 저장소가 쓰는 명령만 흉내 낸다(만료 시간은 다루지 않는다)."""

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

    def pipeline(self, *, transaction: bool = True) -> "FakePipeline":
        return FakePipeline(self)


class FakePipeline:
    """watch한 뒤 값이 바뀌면 execute가 WatchError를 내는 것까지 흉내 낸다."""

    def __init__(self, valkey: FakeValkey) -> None:
        self.valkey = valkey
        self.queued: list[tuple[str, str, dict[str, Any]]] | None = None

    async def __aenter__(self) -> "FakePipeline":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def watch(self, key: str) -> None:
        self.key, self.seen, self.queued = key, self.valkey.data.get(key), None

    async def get(self, key: str) -> str | None:
        return await self.valkey.get(key)

    def multi(self) -> None:
        self.queued = []

    def set(self, key: str, value: str, **options: Any) -> None:
        self.queued.append((key, value, options))

    async def execute(self) -> list[bool | None]:
        if self.valkey.data.get(self.key) != self.seen:
            raise WatchError()
        return [await self.valkey.set(k, v, **options) for k, v, options in self.queued]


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
