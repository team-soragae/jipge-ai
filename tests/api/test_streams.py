"""끝 이벤트가 오지 않는 Stream을 닫는지 확인한다 (Refs #32). Valkey는 가짜다."""

import json
import time
from typing import Any

import pytest

from app.api import streams
from app.api.streams import EVENTS_MAX_SECONDS, read_events


class FakeValkey:
    """이벤트 목록 하나를 가진 Stream. 새 이벤트가 없으면 기다리지 않고 빈 결과를 준다."""

    def __init__(self, entries: list[tuple[str, dict[str, str]]]) -> None:
        self.entries = entries
        self.arrives_later: list[tuple[str, dict[str, str]]] = []

    async def xread(self, keys: dict[str, str], block: int) -> list[Any]:
        [(key, last)] = keys.items()
        new = [entry for entry in self.entries if last == "0" or entry[0] > last]
        if not new:
            self.entries += self.arrives_later
            self.arrives_later = []
        return [(key, new)] if new else []

    async def xrange(self, key: str, count: int) -> list[Any]:
        return self.entries[:count]


def event_id(seconds_ago: float) -> str:
    return f"{int((time.time() - seconds_ago) * 1000)}-0"


STATUS = {"event": "status", "data": "{}"}
DONE = {"event": "done", "data": "{}"}


@pytest.fixture
def use_stream(monkeypatch: pytest.MonkeyPatch):
    def use(*entries: tuple[str, dict[str, str]]) -> FakeValkey:
        fake = FakeValkey(list(entries))
        monkeypatch.setattr(streams, "get_valkey", lambda: fake)
        return fake

    return use


async def collect(last_event_id: str | None = None) -> list[Any]:
    return [event async for event in read_events("key", last_event_id)]


@pytest.mark.anyio
async def test_old_stream_ends_with_error(use_stream) -> None:
    """서버가 재시작돼 끝 이벤트가 없으면, 시작 150초 뒤 error를 보내고 닫는다."""
    started = event_id(EVENTS_MAX_SECONDS + 5)
    use_stream((started, STATUS))

    status, error = await collect()

    assert (status.event, error.event) == ("status", "error")
    data = json.loads(error.raw_data)
    assert (data["code"], data["retryable"]) == ("AI_FAILED", True)
    # 화면은 이미 받은 ID의 이벤트를 버린다. 새 ID여야 한다
    assert error.id == started.replace("-0", "-1")


@pytest.mark.anyio
async def test_reconnect_does_not_extend_time(use_stream) -> None:
    """재연결해도 시작 시각은 첫 이벤트다. 마지막으로 받은 이벤트부터 다시 세지 않는다."""
    recent = event_id(1)
    use_stream((event_id(EVENTS_MAX_SECONDS + 5), STATUS), (recent, STATUS))

    [error] = await collect(recent)

    assert error.event == "error"


@pytest.mark.anyio
async def test_running_stream_keeps_waiting(use_stream) -> None:
    """150초가 안 지났으면 이벤트가 잠시 없어도 기다린다."""
    fake = use_stream((event_id(EVENTS_MAX_SECONDS - 10), STATUS))
    fake.arrives_later = [(event_id(0), DONE)]

    assert [event.event for event in await collect()] == ["status", "done"]


@pytest.mark.anyio
@pytest.mark.parametrize("last_event_id", [None, "1700000000000-3"])
async def test_missing_stream_ends_with_error(use_stream, last_event_id) -> None:
    """구독하는 사이 보관 시간이 지나 Stream이 사라지면 기다리지 않고 닫는다."""
    use_stream()

    [error] = await collect(last_event_id)

    assert error.event == "error"
    assert error.id != last_event_id
