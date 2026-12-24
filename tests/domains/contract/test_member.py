"""위험분석 회원 확인 테스트."""

import pytest
from starlette.requests import Request

from app.clients import spring
from app.domains.contract import member


def _request(token: str) -> Request:
    cookie = f"{spring.get_spring_settings().session_cookie_name}={token}"
    return Request({"type": "http", "headers": [(b"cookie", cookie.encode())]})


@pytest.mark.anyio
async def test_returns_subject_from_session_cookie(monkeypatch):
    """쿠키의 세션 JWT를 공통 함수로 검증하고, 그 결과(subject)를 그대로 돌려준다."""

    async def verified(token: str | None) -> dict[str, str]:
        return {"type": "MEMBER", "id": token or ""}

    monkeypatch.setattr(member, "subject_from_jwt", verified)

    assert await member.require_member(_request("7")) == {"type": "MEMBER", "id": "7"}
