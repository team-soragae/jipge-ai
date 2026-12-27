"""계약 도메인 테스트 공통 준비물."""

import pytest
from fastapi import status

from app.clients import spring
from app.core.exceptions import JipgeError
from app.domains.contract import member


class _FakeLoginRequired(JipgeError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "LOGIN_REQUIRED"
    message = "로그인 후 이용할 수 있습니다."


async def _fake_subject_from_jwt(token: str | None) -> dict[str, str]:
    """테스트용 회원 확인. 쿠키 값을 회원 ID로 쓴다(서명 검증 없음)."""
    if not token:
        raise _FakeLoginRequired()
    return {"type": "MEMBER", "id": token}


@pytest.fixture(autouse=True)
def fake_member_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 JWT 검증(공통, 소민) 대신 가짜 회원 확인을 쓴다.

    계약 테스트가 JWKS 서명 검증(외부 키 조회)에 영향을 받지 않게 한다.
    """
    monkeypatch.setattr(member, "subject_from_jwt", _fake_subject_from_jwt)


@pytest.fixture
def login():
    """login(client, "1"): 회원 1로 로그인한 것처럼 쿠키를 넣는다."""

    def _login(client, member_id: str) -> None:
        client.cookies.set(spring.get_spring_settings().session_cookie_name, member_id)

    return _login
