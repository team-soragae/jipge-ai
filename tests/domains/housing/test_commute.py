"""통근 시간 계산 테스트. 실제 노선 지도 대신 작은 가짜 지도로 검증한다.

위도 0.001도는 약 111m다. 역 사이를 0.1도(약 11km) 떨어뜨려 걷기로는 이길 수 없게 한다.
"""

import json

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.domains.housing import commute
from app.domains.housing.commute import (
    LineRow,
    LinkRow,
    Place,
    StopRow,
    build_graph,
    cache_key,
    cell_center,
    cell_of,
    clear_commute_cache,
    commute_minutes,
    first_wait,
    get_commute_minutes,
    round_minutes,
    walk_minutes,
)

LAT, LNG = 37.4, 127.0
SUBWAY = LineRow("SUBWAY:1호선", "SUBWAY", None)
SUBWAY2 = LineRow("SUBWAY:2호선", "SUBWAY", None)
BUS = LineRow("BUS:1", "BUS", 10.0)


def stop(stop_id, lat, lng=LNG):
    return StopRow(stop_id, lat, lng)


def minutes_from(graph, lat, lng, work_lat, work_lng=LNG):
    return commute_minutes(graph, [Place("D", lat, lng)], work_lat, work_lng)["D"]


def test_walk_minutes_uses_detour_and_speed():
    assert walk_minutes(800) == pytest.approx(13.0)  # 800m × 1.3 ÷ 80m/분


@pytest.mark.parametrize(
    ("mode", "headway", "expected"),
    [("SUBWAY", None, 3.0), ("SUBWAY", 10.0, 3.0), ("BUS", 10.0, 5.0), ("BUS", None, 3.0)],
)
def test_first_wait(mode, headway, expected):
    assert first_wait(mode, headway) == expected


@pytest.mark.parametrize(("value", "expected"), [(2.5, 3), (3.49, 3), (13.5, 14), (0.4, 0)])
def test_round_minutes_rounds_half_up(value, expected):
    assert round_minutes(value) == expected


def test_one_line_adds_first_wait_and_dwell():
    # A → B 지하철 10분. 동은 A에, 직장은 B에 있다
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "A", "B", 10)]
    )

    # 첫 대기 3 + 10 + 정차 0.5 = 13.5 → 14
    assert minutes_from(graph, LAT, LNG, LAT + 0.1) == 14


def test_links_are_directed():
    # B → A만 있으면 A에서 B로는 탈 수 없어 걸어가야 한다
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "B", "A", 10)]
    )

    assert minutes_from(graph, LAT, LNG, LAT + 0.1) > 60


def test_transfer_at_same_stop_adds_five_minutes():
    # 1호선 A → B, 2호선 B → C
    stops = [stop("A", LAT), stop("B", LAT + 0.1), stop("C", LAT + 0.2)]
    links = [LinkRow(SUBWAY.line_id, "A", "B", 10), LinkRow(SUBWAY2.line_id, "B", "C", 10)]
    graph = build_graph([SUBWAY, SUBWAY2], stops, links)

    # 3 + 10.5 + 환승 5 + 10.5 = 29
    assert minutes_from(graph, LAT, LNG, LAT + 0.2) == 29


@pytest.mark.parametrize(("gap", "connected"), [(0.003, True), (0.006, False)])
def test_walking_transfer_within_500m_only(gap, connected):
    # 1호선 A → B, 2호선 B2 → C. B와 B2는 약 333m 또는 약 666m 떨어져 있다
    stops = [
        stop("A", LAT),
        stop("B", LAT + 0.1),
        stop("B2", LAT + 0.1 + gap),
        stop("C", LAT + 0.2),
    ]
    links = [LinkRow(SUBWAY.line_id, "A", "B", 10), LinkRow(SUBWAY2.line_id, "B2", "C", 10)]
    graph = build_graph([SUBWAY, SUBWAY2], stops, links)

    result = minutes_from(graph, LAT, LNG, LAT + 0.2)

    if connected:
        walk = walk_minutes(gap * 111_000)
        assert result == pytest.approx(3 + 10.5 + walk + 5 + 10.5, abs=1)
    else:
        assert result > 60  # 갈아탈 수 없어 대중교통 경로가 없다


def test_bus_waits_half_headway_and_rides_slower():
    graph = build_graph(
        [BUS], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(BUS.line_id, "A", "B", 20)]
    )

    # 배차 10분 ÷ 2 = 5 + 버스 20분 × 1.3 = 26 + 정차 0.5 = 31.5 → 32
    assert minutes_from(graph, LAT, LNG, LAT + 0.1) == 32


def test_walking_only_when_faster():
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "A", "B", 10)]
    )

    # 직장이 동에서 약 333m: 걷기 333 × 1.3 ÷ 80 ≈ 5.4분
    assert minutes_from(graph, LAT, LNG, LAT + 0.003) == 5


def test_walks_to_stops_within_access_radius():
    # 동은 A에서 약 1km 떨어져 있다
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "A", "B", 10)]
    )

    expected = walk_minutes(0.009 * 111_000) + 3 + 10.5
    assert minutes_from(graph, LAT - 0.009, LNG, LAT + 0.1) == pytest.approx(expected, abs=1)


def test_uses_nearest_stop_when_none_within_access_radius():
    # 동은 A에서 약 2.2km 떨어져 1.5km 안에 역이 없다
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "A", "B", 10)]
    )

    expected = walk_minutes(0.02 * 111_000) + 3 + 10.5
    assert minutes_from(graph, LAT - 0.02, LNG, LAT + 0.1) == pytest.approx(expected, abs=1)


def test_returns_every_place():
    graph = build_graph(
        [SUBWAY], [stop("A", LAT), stop("B", LAT + 0.1)], [LinkRow(SUBWAY.line_id, "A", "B", 10)]
    )
    places = [Place("D1", LAT, LNG), Place("D2", LAT + 0.1, LNG)]

    result = commute_minutes(graph, places, LAT + 0.1, LNG)

    assert result == {"D1": 14, "D2": 0}


# ---------------------------------------------------------------- 캐시


class FakeValkey:
    """get·set·scan_iter·delete만 흉내 낸다. fail=True면 모든 명령이 실패한다."""

    def __init__(self, data=None, fail=False):
        self.data = dict(data or {})
        self.ttl = {}
        self.fail = fail

    def _check(self):
        if self.fail:
            raise RedisConnectionError("down")

    async def get(self, key):
        self._check()
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self._check()
        self.data[key] = value
        self.ttl[key] = ex

    async def scan_iter(self, match, count=None):
        self._check()
        prefix = match.rstrip("*")
        for key in list(self.data):
            if key.startswith(prefix):
                yield key

    async def delete(self, *keys):
        self._check()
        for key in keys:
            self.data.pop(key, None)


@pytest.fixture
def fake_compute(monkeypatch):
    """DB와 계산을 가짜로 바꾸고, 계산에 들어온 좌표를 기록한다."""
    calls = []

    async def fake_load_graph(_conn):
        return "graph", ["places"]

    def fake_commute(graph, places, lat, lng):
        calls.append((lat, lng))
        return {"1111010100": 30}

    monkeypatch.setattr(commute, "load_graph", fake_load_graph)
    monkeypatch.setattr(commute, "commute_minutes", fake_commute)
    return calls


def test_same_cell_for_nearby_points_and_center_inside_cell():
    cell = cell_of(37.5663, 126.9779)

    lat, lng = cell_center(cell)

    assert cell_of(lat, lng) == cell
    assert cache_key(cell) == f"commute:{cell[0]}:{cell[1]}"
    assert cell_of(37.5663 + 0.01, 126.9779) != cell  # 약 1.1km 북쪽은 다른 칸


@pytest.mark.anyio
async def test_cache_miss_computes_at_cell_center_and_saves(fake_compute):
    valkey = FakeValkey()

    result = await get_commute_minutes(None, valkey, 37.5663, 126.9779)

    key = cache_key(cell_of(37.5663, 126.9779))
    assert result == {"1111010100": 30}
    assert json.loads(valkey.data[key]) == result
    assert valkey.ttl[key] == 30 * 24 * 60 * 60
    assert fake_compute == [pytest.approx(cell_center(cell_of(37.5663, 126.9779)))]
    assert "37.5663" not in valkey.data[key]  # 직장 좌표 원본은 저장하지 않는다


@pytest.mark.anyio
async def test_cache_hit_skips_computing(fake_compute):
    key = cache_key(cell_of(37.5663, 126.9779))
    valkey = FakeValkey({key: '{"1111010100":12}'})

    result = await get_commute_minutes(None, valkey, 37.5663, 126.9779)

    assert result == {"1111010100": 12}
    assert fake_compute == []


@pytest.mark.anyio
async def test_computes_without_cache_when_valkey_is_down(fake_compute):
    result = await get_commute_minutes(None, FakeValkey(fail=True), 37.5663, 126.9779)

    assert result == {"1111010100": 30}


@pytest.mark.anyio
async def test_clear_commute_cache_deletes_commute_keys_only():
    valkey = FakeValkey({"commute:1:2": "{}", "commute:3:4": "{}", "guest:abc": "x"})

    count = await clear_commute_cache(valkey)

    assert count == 2
    assert list(valkey.data) == ["guest:abc"]
