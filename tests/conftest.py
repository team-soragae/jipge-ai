"""공통 pytest fixture."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import create_app


@pytest.fixture(autouse=True)
def llm_switch_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """각자의 .env와 상관없이 LLM 스위치를 켠다. 모델은 각 테스트가 가짜로 바꾼다."""
    monkeypatch.setenv("LLM_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client() -> Iterator[TestClient]:
    get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    get_settings.cache_clear()


@pytest.fixture
def anyio_backend() -> str:
    """async 테스트는 `@pytest.mark.anyio`를 붙여 작성합니다."""
    return "asyncio"
