import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings


def test_health_returns_ok(client: TestClient) -> None:
    res = client.get("/health")

    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.json()["app"] == "jipge-ai"


def test_request_id_is_propagated(client: TestClient) -> None:
    res = client.get("/health", headers={"X-Request-ID": "test-rid-123"})

    assert res.headers["X-Request-ID"] == "test-rid-123"


def test_request_id_is_generated_when_missing(client: TestClient) -> None:
    res = client.get("/health")

    assert res.headers["X-Request-ID"]


def test_readiness_returns_503_when_db_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DB에 연결할 수 없으면 503과 함께 상태만 반환하고 원인은 노출하지 않습니다."""
    from app.db import session

    session.get_engine.cache_clear()
    monkeypatch.setenv("DB_PORT", "1")  # 연결 불가능한 포트
    get_settings.cache_clear()
    try:
        res = client.get("/health/ready")
    finally:
        session.get_engine.cache_clear()
        get_settings.cache_clear()

    assert res.status_code == 503
    assert res.json() == {"status": "unavailable", "checks": {"db": "unavailable"}}
