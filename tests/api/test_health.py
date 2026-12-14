from fastapi.testclient import TestClient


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
