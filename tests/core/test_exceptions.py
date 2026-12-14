from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.exceptions import DomainError, register_exception_handlers


class _Body(BaseModel):
    value: int


def _make_client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/domain-error")
    async def domain_error() -> None:
        raise DomainError("조건이 부족합니다.", detail={"missing": ["income"]})

    @app.get("/unexpected")
    async def unexpected() -> None:
        raise RuntimeError("internal secret")

    @app.post("/validate")
    async def validate(body: _Body) -> _Body:
        return body

    return TestClient(app, raise_server_exceptions=False)


def test_jipge_error_is_converted_to_error_response() -> None:
    res = _make_client().get("/domain-error")

    assert res.status_code == 422
    body = res.json()
    assert body["code"] == "DOMAIN_ERROR"
    assert body["message"] == "조건이 부족합니다."
    assert body["detail"] == {"missing": ["income"]}
    assert "request_id" in body


def test_unexpected_error_hides_internal_message() -> None:
    res = _make_client().get("/unexpected")

    assert res.status_code == 500
    assert res.json()["code"] == "INTERNAL_ERROR"
    assert "internal secret" not in res.text


def test_validation_error_format() -> None:
    res = _make_client().post("/validate", json={"value": "not-int"})

    assert res.status_code == 422
    assert res.json()["code"] == "VALIDATION_ERROR"
