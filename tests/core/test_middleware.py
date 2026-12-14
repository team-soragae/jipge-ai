from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import register_exception_handlers
from app.core.middleware import RequestContextMiddleware


def _make_client() -> TestClient:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    @app.get("/ok")
    async def ok() -> dict:
        return {"ok": True}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal secret")

    return TestClient(app, raise_server_exceptions=False)


def test_request_id_header_is_propagated() -> None:
    res = _make_client().get("/ok", headers={"X-Request-ID": "rid-abc_1.2"})

    assert res.headers["X-Request-ID"] == "rid-abc_1.2"


def test_invalid_request_id_is_replaced() -> None:
    res = _make_client().get("/ok", headers={"X-Request-ID": "bad id\nforged-log"})

    assert res.headers["X-Request-ID"] != "bad id\nforged-log"
    assert len(res.headers["X-Request-ID"]) == 32


def test_unhandled_error_keeps_request_id() -> None:
    res = _make_client().get("/boom", headers={"X-Request-ID": "rid-500"})

    assert res.status_code == 500
    assert res.headers["X-Request-ID"] == "rid-500"
    assert res.json()["request_id"] == "rid-500"
    assert res.json()["code"] == "INTERNAL_ERROR"
    assert "internal secret" not in res.text


def test_not_found_uses_common_error_format() -> None:
    res = _make_client().get("/missing", headers={"X-Request-ID": "rid-404"})

    assert res.status_code == 404
    assert res.json()["code"] == "NOT_FOUND"
    assert res.json()["request_id"] == "rid-404"
