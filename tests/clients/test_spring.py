"""Spring 내부 API 요청 헤더 테스트 (Refs #19). 네트워크 없이 돈다.

기준: backend ServiceTokenInterceptor(X-Service-Token), TurnTokenService(X-Turn-Token),
RunTokenService(X-Run-Token).
"""

from collections.abc import Callable

import httpx
import pytest

from app.clients import spring

API_TOKEN = "test-api-token"
WORKER_TOKEN = "test-worker-token"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Spring 대신 가짜 응답을 주고, 보낸 요청을 모아 돌려준다."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        spring.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    return requests


@pytest.fixture
def use_tokens(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str], None]:
    """환경 변수로 서비스 토큰을 정한다. 개발자의 .env는 읽지 않는다."""

    def _use(api: str, worker: str) -> None:
        monkeypatch.setenv("INTERNAL_AI_API_TOKEN", api)
        monkeypatch.setenv("INTERNAL_AI_WORKER_TOKEN", worker)
        settings = spring.SpringSettings(_env_file=None)
        monkeypatch.setattr(spring, "get_spring_settings", lambda: settings)

    return _use


@pytest.mark.anyio
async def test_accept_turn_sends_api_token_and_jwt(sent, use_tokens) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.accept_turn("c_1", "m_1", {"type": "message", "text": "안녕"}, "user-jwt")

    headers = sent[0].headers
    assert sent[0].url.path == "/internal/v1/conversations/c_1/turns"
    assert headers["X-Service-Token"] == API_TOKEN
    assert headers["Authorization"] == "Bearer user-jwt"
    assert "X-Turn-Token" not in headers  # 턴 토큰은 접수 응답으로 받는다


@pytest.mark.anyio
@pytest.mark.parametrize(
    "report_turn, path",
    [
        (spring.complete_turn, "/internal/v1/turns/t_1/complete"),
        (spring.fail_turn, "/internal/v1/turns/t_1/fail"),
    ],
)
async def test_turn_report_sends_worker_and_turn_token(sent, use_tokens, report_turn, path) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await report_turn("t_1", "turn-token", {})

    headers = sent[0].headers
    assert sent[0].url.path == path
    assert headers["X-Service-Token"] == WORKER_TOKEN
    assert headers["X-Turn-Token"] == "turn-token"
    assert "Authorization" not in headers


@pytest.mark.anyio
async def test_accept_run_sends_api_token_and_jwt(sent, use_tokens) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.accept_run("user-jwt")

    assert sent[0].url.path == "/internal/v1/runs"
    assert sent[0].headers["X-Service-Token"] == API_TOKEN
    assert sent[0].headers["Authorization"] == "Bearer user-jwt"
    assert sent[0].content == b""  # 실행 접수는 요청 본문이 없다


@pytest.mark.anyio
async def test_guest_turn_sends_guest_id_and_ip(sent, use_tokens) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.accept_turn("c_1", "m_1", {}, None, guest_id="g_1", client_ip="203.0.113.7")

    headers = sent[0].headers
    assert headers["X-Service-Token"] == API_TOKEN
    assert headers["X-Guest-Id"] == "g_1"
    assert headers["X-Client-IP"] == "203.0.113.7"
    assert "Authorization" not in headers


@pytest.mark.anyio
async def test_guest_run_sends_guest_id(sent, use_tokens) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.accept_run(None, guest_id="g_1")

    assert sent[0].headers["X-Guest-Id"] == "g_1"
    assert "Authorization" not in sent[0].headers


@pytest.mark.anyio
async def test_member_request_does_not_send_guest_headers(sent, use_tokens) -> None:
    # 로그인해도 비회원 쿠키는 남아 있다. 회원이면 비회원 ID와 IP를 보내지 않는다
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.accept_turn("c_1", "m_1", {}, "user-jwt", guest_id="g_1", client_ip="203.0.113.7")
    await spring.accept_run("user-jwt", guest_id="g_1")

    for request in sent:
        assert request.headers["Authorization"] == "Bearer user-jwt"
        assert "X-Guest-Id" not in request.headers
        assert "X-Client-IP" not in request.headers


@pytest.mark.parametrize(
    "session, guest", [("session", "guest"), ("__Host-session", "__Host-guest")]
)
def test_guest_cookie_name_follows_session_cookie(session, guest) -> None:
    settings = spring.SpringSettings(_env_file=None, session_cookie_name=session)

    assert settings.guest_cookie_name == guest


@pytest.mark.anyio
async def test_complete_run_sends_worker_and_run_token(sent, use_tokens) -> None:
    use_tokens(API_TOKEN, WORKER_TOKEN)

    await spring.complete_run({}, "run-token")

    assert sent[0].url.path == "/internal/v1/runs/complete"
    assert sent[0].headers["X-Service-Token"] == WORKER_TOKEN
    assert sent[0].headers["X-Run-Token"] == "run-token"


@pytest.mark.anyio
async def test_empty_service_token_is_not_sent(sent, use_tokens) -> None:
    # 로컬은 .env에 이름만 있고 값이 비어 있다
    use_tokens("", "")

    await spring.accept_turn("c_1", "m_1", {}, None)
    await spring.complete_turn("t_1", "turn-token", {})

    assert all("X-Service-Token" not in request.headers for request in sent)


def test_service_tokens_are_hidden_in_repr(use_tokens) -> None:
    # 설정을 로그에 찍어도 토큰 값이 보이면 안 된다
    use_tokens(API_TOKEN, WORKER_TOKEN)

    text = repr(spring.get_spring_settings())

    assert API_TOKEN not in text
    assert WORKER_TOKEN not in text


@pytest.mark.anyio
@pytest.mark.parametrize("headers", [{"Retry-After": "3600"}, {}], ids=["있음", "없음"])
async def test_error_keeps_retry_after(monkeypatch, headers) -> None:
    """Spring이 보낸 Retry-After를 오류에 담는다. 없으면 만들지 않는다."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = {"code": "QUOTA_EXCEEDED", "detail": "안내 문구"}
        return httpx.Response(429, headers=headers, json=body)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        spring.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )

    with pytest.raises(spring.SpringError) as caught:
        await spring.accept_turn("c_1", "m_1", {}, None, guest_id="g_1", client_ip="203.0.113.7")

    assert (caught.value.status_code, caught.value.headers) == (429, headers)
