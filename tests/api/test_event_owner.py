"""턴·실행 이벤트를 본인만 볼 수 있는지 확인한다 (Refs #137). Valkey와 JWT 검증은 가짜다."""

from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api import agent, auth, runs, streams
from app.api.auth import SessionExpiredError
from app.clients import spring
from app.clients.jwks import UpstreamUnavailableError


class FakeValkey:
    """Stream과 문자열 키를 dict로 흉내 낸다."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def set(self, key: str, value: str, ex: int) -> None:
        self.data[key] = value

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def exists(self, key: str) -> int:
        return int(key in self.data)

    async def expire(self, key: str, seconds: int) -> None:
        pass

    async def xadd(self, key: str, fields: dict[str, str]) -> None:
        self.data.setdefault(key, []).append(fields)

    async def xread(self, keys: dict[str, str], block: int) -> list[Any]:
        [(key, last)] = keys.items()
        entries = [(f"{i}-0", fields) for i, fields in enumerate(self.data[key], start=1)]
        return [(key, [entry for entry in entries if entry[0] > last])]


@pytest.fixture
def valkey(monkeypatch: pytest.MonkeyPatch) -> FakeValkey:
    fake = FakeValkey()
    monkeypatch.setattr(streams, "get_valkey", lambda: fake)
    monkeypatch.setattr(auth, "get_valkey", lambda: fake)

    # 쿠키 값 "member-1"을 회원 1의 JWT로 본다
    async def fake_verify(token: str) -> dict[str, Any]:
        if not token.startswith("member-"):
            raise SessionExpiredError()
        return {"sub": token.removeprefix("member-")}

    monkeypatch.setattr(auth, "verify_session_jwt", fake_verify)
    return fake


@pytest.fixture
def turn_url(client, valkey, monkeypatch: pytest.MonkeyPatch) -> str:
    """회원 1이 만든 턴의 이벤트 주소."""

    async def fake_accept(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"turnId": "t_1", "subject": {"type": "MEMBER", "id": "1"}}

    async def fake_run(key: str, *args: Any) -> None:
        await streams.publish_event(key, "done", {})

    monkeypatch.setattr(agent.spring, "accept_turn", fake_accept)
    monkeypatch.setattr(agent, "_run_turn", fake_run)
    login(client, "member-1")
    body = {"clientMessageId": "c_1", "input": {"type": "message", "text": "안녕"}}
    return client.post("/ai/v1/conversations/c_1/turns", json=body).json()["eventsUrl"]


@pytest.fixture
def run_url(client, valkey, monkeypatch: pytest.MonkeyPatch) -> str:
    """회원 1이 만든 탭 실행의 이벤트 주소."""

    async def fake_accept(jwt: str | None, guest_id: str | None) -> dict[str, Any]:
        return {"runToken": "run-token", "subject": {"type": "MEMBER", "id": "1"}}

    async def fake_run(key: str, *args: Any) -> None:
        await streams.publish_event(key, "done", {})

    monkeypatch.setattr(runs.spring, "accept_run", fake_accept)
    monkeypatch.setattr(runs, "_run_tool", fake_run)
    login(client, "member-1")
    body = {"clientRunId": "r_1", "input": {}}
    return client.post("/ai/v1/tools/recommend_regions/runs", json=body).json()["eventsUrl"]


@pytest.fixture(params=["turn_url", "run_url"])
def url(request: pytest.FixtureRequest) -> str:
    return request.getfixturevalue(request.param)


def login(client, token: str | None, guest_id: str | None = None) -> None:
    settings = spring.get_spring_settings()
    client.cookies.clear()
    if token:
        client.cookies.set(settings.session_cookie_name, token)
    if guest_id:
        client.cookies.set(settings.guest_cookie_name, guest_id)


def test_owner_can_read_events(client, url) -> None:
    response = client.get(url)

    assert response.status_code == 200
    assert "event: status" in response.text
    assert "event: done" in response.text


@pytest.mark.parametrize(
    "token, status, code",
    [
        ("member-2", 403, "FORBIDDEN_RESOURCE"),
        ("expired", 401, "SESSION_EXPIRED"),
        (None, 401, "LOGIN_REQUIRED"),
    ],
    ids=["다른회원", "만료", "로그인안함"],
)
def test_others_cannot_read_events(client, url, token, status, code) -> None:
    login(client, token)
    response = client.get(url)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert "event:" not in response.text


def test_guest_with_same_id_is_not_owner(client, valkey, url) -> None:
    """저장된 사용자가 비회원 1이면 회원 1도 볼 수 없다."""
    [owner_key] = [key for key in valkey.data if key.endswith(":owner")]
    valkey.data[owner_key] = "GUEST:1"

    assert client.get(url).status_code == 403


@pytest.mark.parametrize(
    "token, guest_id, status, code",
    [
        (None, "g_1", 200, None),
        (None, "g_2", 403, "FORBIDDEN_RESOURCE"),
        ("member-1", "g_1", 403, "FORBIDDEN_RESOURCE"),
        ("expired", "g_1", 401, "SESSION_EXPIRED"),
        (None, None, 401, "LOGIN_REQUIRED"),
    ],
    ids=["본인", "다른비회원", "회원", "만료된회원", "쿠키없음"],
)
def test_guest_events_are_visible_to_that_guest_only(
    client, valkey, url, token, guest_id, status, code
) -> None:
    """세션 쿠키가 있으면 항상 회원이다. 만료돼도 비회원으로 바뀌지 않는다."""
    [owner_key] = [key for key in valkey.data if key.endswith(":owner")]
    valkey.data[owner_key] = "GUEST:g_1"

    login(client, token, guest_id)
    response = client.get(url)

    assert response.status_code == status
    if code:
        assert response.json()["code"] == code


def test_unknown_owner_is_blocked(client, valkey, url) -> None:
    """누가 만들었는지 저장되지 않은 이벤트는 보여 주지 않는다."""
    [owner_key] = [key for key in valkey.data if key.endswith(":owner")]
    del valkey.data[owner_key]

    assert client.get(url).status_code == 403


@pytest.mark.parametrize("path", ["turns/t_none/events", "runs/run_none/events"])
def test_missing_events_return_404(client, valkey, path) -> None:
    login(client, "member-1")

    assert client.get(f"/ai/v1/{path}").status_code == 404


@pytest.mark.anyio
async def test_run_without_owner_needs_login(client, valkey) -> None:
    """등기부 분석은 아직 사용자를 넘기지 않는다. 로그인한 회원이면 볼 수 있다."""
    run_id, key = await runs.start_run("등기부를 읽고 있어요")
    await streams.publish_event(key, "done", {})
    path = f"/ai/v1/runs/{run_id}/events"

    login(client, "member-2")
    assert client.get(path).status_code == 200
    login(client, None)
    assert client.get(path).status_code == 401
    login(client, None, guest_id="g_1")  # 위험분석은 회원 전용이다
    assert client.get(path).status_code == 403


@pytest.mark.anyio
async def test_events_are_not_created_when_owner_is_not_saved(valkey, monkeypatch) -> None:
    async def broken_set(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(valkey, "set", broken_set)

    with pytest.raises(ConnectionError):
        await runs.start_run("결과를 계산하고 있어요", "MEMBER:1")
    assert valkey.data == {}


@pytest.mark.parametrize("broken", ["exists", "get"])
def test_valkey_failure_is_503(client, valkey, url, monkeypatch, broken) -> None:
    """Valkey 장애는 회원·비회원 모두 503이다. 서버 버그(500)로 보이지 않게 한다."""

    async def down(*args: Any) -> None:
        raise RedisConnectionError("down")

    monkeypatch.setattr(valkey, broken, down)
    for token, guest_id in [("member-1", None), (None, "g_1")]:
        login(client, token, guest_id)
        response = client.get(url)
        assert (response.status_code, response.json()["code"]) == (503, "UPSTREAM_UNAVAILABLE")


@pytest.mark.anyio
async def test_start_events_failure_is_503(valkey, monkeypatch) -> None:
    async def down(*args: Any) -> None:
        raise RedisConnectionError("down")

    monkeypatch.setattr(valkey, "xadd", down)

    with pytest.raises(UpstreamUnavailableError):
        await runs.start_run("결과를 계산하고 있어요", "MEMBER:1")


@pytest.mark.parametrize("path", ["conversations/c_1/turns", "tools/recommend_regions/runs"])
@pytest.mark.parametrize(
    "cookie, status, code",
    [
        ("guest=g_í", 410, "GUEST_EXPIRED"),
        ('guest="g_\\015\\012X-Evil: 1"', 410, "GUEST_EXPIRED"),
        ("session=í", 401, "SESSION_EXPIRED"),
        ("session=í; guest=g_1", 401, "SESSION_EXPIRED"),
    ],
    ids=["비회원", "줄바꿈", "회원", "둘다"],
)
def test_unsafe_cookie_is_rejected_before_spring(
    client, monkeypatch, path, cookie, status, code
) -> None:
    """헤더에 넣을 수 없는 쿠키는 500이 아니라 만료 오류다. Spring을 부르지 않는다."""

    async def must_not_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Spring을 부르면 안 된다")

    settings = spring.SpringSettings(_env_file=None, session_cookie_name="session")
    monkeypatch.setattr(spring, "get_spring_settings", lambda: settings)
    monkeypatch.setattr(spring, "_post", must_not_call)
    body = {
        "clientMessageId": "m_1",
        "clientRunId": "r_1",
        "input": {"type": "message", "text": "안녕"},
    }

    response = client.post(f"/ai/v1/{path}", json=body, headers={"Cookie": cookie.encode()})

    assert (response.status_code, response.json()["code"]) == (status, code)


@pytest.fixture
def replay(client, valkey, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """재전송을 보내는 함수와, 실패 보고한 턴·AI 실행 기록. Valkey에는 아직 이벤트가 없다."""
    calls: dict[str, Any] = {"failed": [], "runs": []}

    async def fake_accept(*args: Any, **kwargs: Any) -> dict[str, Any]:
        subject = {"type": "MEMBER", "id": "1"}
        return {"turnId": "t_1", "turnToken": "token", "subject": subject, "replayed": True}

    async def fake_fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        calls["failed"].append(turn_id)

    async def fake_run(*args: Any) -> None:
        calls["runs"].append(args)

    monkeypatch.setattr(agent.spring, "accept_turn", fake_accept)
    monkeypatch.setattr(agent.spring, "fail_turn", fake_fail)
    monkeypatch.setattr(agent, "_run_turn", fake_run)
    monkeypatch.setattr(streams, "EVENTS_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(streams, "EVENTS_CHECK_SECONDS", 0.01)
    login(client, "member-1")
    body = {"clientMessageId": "c_1", "input": {"type": "message", "text": "안녕"}}
    calls["send"] = lambda: client.post("/ai/v1/conversations/c_1/turns", json=body)
    return calls


def test_replay_without_events_ends_the_turn(replay) -> None:
    """첫 요청이 이벤트를 만들기 전에 끊겼으면, 열 수 없는 주소를 주지 않고 턴을 끝낸다."""
    response = replay["send"]()

    assert (response.status_code, response.json()["code"]) == (503, "UPSTREAM_UNAVAILABLE")
    assert (replay["failed"], replay["runs"]) == (["t_1"], [])


def test_replay_waits_for_first_request(client, valkey, replay, monkeypatch) -> None:
    """첫 요청이 이벤트를 만드는 중이면 기다린다. 정상 턴을 실패로 만들지 않는다."""
    checks: list[str] = []

    async def appears_later(key: str) -> int:
        checks.append(key)
        return int(len(checks) >= 3)

    monkeypatch.setattr(valkey, "exists", appears_later)
    response = replay["send"]()

    assert response.status_code == 202
    assert response.json()["eventsUrl"] == "/ai/v1/turns/t_1/events"
    assert (replay["failed"], replay["runs"], len(checks)) == ([], [], 3)


def test_replay_does_not_fail_turn_when_valkey_is_down(valkey, replay, monkeypatch) -> None:
    """이벤트가 있는지 모르면 턴을 끝내지 않는다. 첫 요청이 실행 중일 수 있다."""

    async def down(*args: Any) -> None:
        raise RedisConnectionError("down")

    monkeypatch.setattr(valkey, "exists", down)
    response = replay["send"]()

    assert response.status_code == 503
    assert (replay["failed"], replay["runs"]) == ([], [])
