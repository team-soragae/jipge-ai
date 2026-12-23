"""통근 시간 계산. (ai #40, 담당: 혜빈)

직장 위치 하나에서 서울 법정동 전부까지의 대중교통 통근 시간(분)을 구한다.
외부 길찾기 API를 부르지 않고, transit_* 테이블의 지하철·버스 노선 지도로 직접 계산한다.
규칙은 지역추천 설계서 4.4절을 따른다.

경로: 동 중심점 → 걸어서 역·정류소 → 지하철·버스(환승 포함) → 걸어서 직장.
걷기만 하는 편이 빠르면 걷기 시간을 쓴다.

계산 방법
- 걷기 = 직선거리 × 1.3 ÷ 시속 4.8km
- 첫 대기 = 지하철 3분, 버스 배차간격 ÷ 2 (배차간격이 없으면 3분)
- 환승 = 5분. 같은 역·정류소에서 갈아타면 5분, 500m 안 다른 역·정류소로 걸어가면 걷는 시간 + 5분
- 정차 = 구간마다 30초
- 버스 구간 시간 × 1.3: 보완 ①(15쌍 실측 비교)에서 버스 경로가 실제보다 짧게 나와 맞춘 값.
  1.0~1.5를 0.1씩 넣어 보니 1.3에서 평균 오차가 가장 작았고(4.3 → 3.1분), 그 뒤로는 줄지 않았다
- 역·정류소 찾기 = 출발점·도착점에서 1.5km 안. 없으면 가장 가까운 1곳
- 결과는 분 단위 정수(반올림)

직장 한 곳에서 거꾸로 한 번만 최단 시간을 구하면(다익스트라), 모든 역·정류소에서 직장까지의
시간이 나온다. 동마다 가까운 역·정류소 시간 중 가장 짧은 것을 고른다.

캐시 (설계서 4.4 캐시)
- 직장 좌표를 500m 격자 칸으로 바꾸고, 칸 중심점에서 계산한다. 같은 칸이면 누가 물어도 같은 값이다.
- Valkey 키 `commute:{칸 x}:{칸 y}`에 동 전부의 시간을 JSON 한 묶음으로 30일 둔다.
  직장 좌표 원본은 저장하지 않는다.
- 노선 지도를 다시 넣으면(load_tables TRANSIT_NETWORK) `commute:*`를 지운다.
- Valkey가 안 되면 캐시 없이 계산한다. 통근 시간은 추천의 필수 값이라 캐시 때문에 멈추지 않는다.
"""

import asyncio
import heapq
import json
import logging
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from pyproj import Transformer
from redis.asyncio import Redis
from redis.exceptions import RedisError
from shapely import STRtree, points
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domains.housing.models import (
    RegionDong,
    TransitLine,
    TransitLink,
    TransitMode,
    TransitStop,
)

WALK_M_PER_MIN = 4800 / 60  # 시속 4.8km
WALK_DETOUR = 1.3  # 직선거리 × 1.3
SUBWAY_FIRST_WAIT_MIN = 3.0
DEFAULT_FIRST_WAIT_MIN = 3.0  # 배차간격이 없는 버스
TRANSFER_MIN = 5.0
DWELL_MIN = 0.5
BUS_TIME_FACTOR = 1.3  # 버스 구간 속도(sectSpd)가 출근 시간보다 빨라서 늘린다. 위 설명 참고
ACCESS_RADIUS_M = 1500.0
TRANSFER_RADIUS_M = 500.0

CELL_M = 500  # 직장 격자 칸 한 변
CACHE_PREFIX = "commute:"
CACHE_TTL_SEC = 30 * 24 * 60 * 60  # 30일

LATLNG_CRS = "EPSG:4326"
METER_CRS = "EPSG:5186"  # 거리를 m로 재려고 평면 좌표로 바꾼다

_to_meters = Transformer.from_crs(LATLNG_CRS, METER_CRS, always_xy=True)
_to_latlng = Transformer.from_crs(METER_CRS, LATLNG_CRS, always_xy=True)

logger = logging.getLogger(__name__)


def walk_minutes(meters: float) -> float:
    return meters * WALK_DETOUR / WALK_M_PER_MIN


def first_wait(mode: str, headway_min: float | None) -> float:
    if mode == TransitMode.SUBWAY:
        return SUBWAY_FIRST_WAIT_MIN
    return headway_min / 2 if headway_min else DEFAULT_FIRST_WAIT_MIN


def round_minutes(value: float) -> int:
    """0.5는 올린다. (파이썬 round()는 짝수 쪽으로 맞춰서 쓰지 않는다)"""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class LineRow:
    line_id: str
    mode: str
    headway_min: float | None


@dataclass(frozen=True)
class StopRow:
    stop_id: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class LinkRow:
    line_id: str
    from_stop_id: str
    to_stop_id: str
    minutes: float


@dataclass(frozen=True)
class Place:
    """통근을 계산할 출발점. 동 코드와 중심 좌표."""

    code: str
    latitude: float
    longitude: float


@dataclass
class TransitGraph:
    """노선 지도를 계산하기 좋은 모양으로 바꾼 것. 직장과 관계없이 한 번만 만든다.

    노드는 두 종류다.
    - 정류 노드(0 ~ 역 수-1): 역·정류소에 서 있는 상태
    - 탑승 노드: (역, 노선) 차 안에 있는 상태
    간선은 직장 쪽으로 거꾸로 따라가도록 "도착 노드 → [(출발 노드, 시간)]"으로 저장한다.
    """

    stop_xy: list[tuple[float, float]]
    tree: STRtree
    ride_nodes: dict[int, list[tuple[int, float]]]  # 역 → [(탑승 노드, 첫 대기)]
    reverse_edges: list[list[tuple[int, float]]] = field(repr=False)

    @property
    def stop_count(self) -> int:
        return len(self.stop_xy)

    def nearby_stops(self, x: float, y: float, radius: float) -> list[tuple[int, float]]:
        """반경 안 역·정류소와 거리(m). 없으면 가장 가까운 1곳."""
        point = points(x, y)
        found = self.tree.query(point, predicate="dwithin", distance=radius)
        if len(found) == 0:
            found = [self.tree.nearest(point)]
        return [(int(i), math.dist((x, y), self.stop_xy[int(i)])) for i in found]


def to_xy(latitude: float, longitude: float) -> tuple[float, float]:
    return _to_meters.transform(longitude, latitude)


def build_graph(
    lines: Iterable[LineRow], stops: Iterable[StopRow], links: Iterable[LinkRow]
) -> TransitGraph:
    line_info = {line.line_id: line for line in lines}
    stop_list = list(stops)
    stop_index = {s.stop_id: i for i, s in enumerate(stop_list)}
    stop_xy = [to_xy(s.latitude, s.longitude) for s in stop_list]
    tree = STRtree(points(stop_xy))

    reverse: list[list[tuple[int, float]]] = [[] for _ in stop_list]
    ride: dict[tuple[int, str], int] = {}
    ride_nodes: dict[int, list[tuple[int, float]]] = {}

    def ride_node(stop: int, line_id: str) -> int:
        key = (stop, line_id)
        if key not in ride:
            node = len(reverse)
            ride[key] = node
            reverse.append([])
            line = line_info[line_id]
            ride_nodes.setdefault(stop, []).append((node, first_wait(line.mode, line.headway_min)))
            reverse[stop].append((node, 0.0))  # 내리기: 탑승 → 정류
            reverse[node].append((stop, TRANSFER_MIN))  # 갈아타기: 정류 → 탑승
        return ride[key]

    for link in links:
        a = ride_node(stop_index[link.from_stop_id], link.line_id)
        b = ride_node(stop_index[link.to_stop_id], link.line_id)
        factor = BUS_TIME_FACTOR if line_info[link.line_id].mode == TransitMode.BUS else 1.0
        reverse[b].append((a, link.minutes * factor + DWELL_MIN))

    # 걸어서 갈아타기: 500m 안의 다른 역·정류소
    left, right = tree.query(points(stop_xy), predicate="dwithin", distance=TRANSFER_RADIUS_M)
    for i, j in zip(left.tolist(), right.tolist(), strict=True):
        if i != j:
            reverse[j].append((i, walk_minutes(math.dist(stop_xy[i], stop_xy[j]))))

    return TransitGraph(stop_xy, tree, ride_nodes, reverse)


def times_to(graph: TransitGraph, x: float, y: float) -> list[float]:
    """모든 노드에서 (x, y)까지 걸리는 시간(분). 갈 수 없으면 inf."""
    times = [math.inf] * len(graph.reverse_edges)
    heap: list[tuple[float, int]] = []
    for stop, meters in graph.nearby_stops(x, y, ACCESS_RADIUS_M):
        minutes = walk_minutes(meters)
        if minutes < times[stop]:
            times[stop] = minutes
            heap.append((minutes, stop))
    heapq.heapify(heap)
    while heap:
        current, node = heapq.heappop(heap)
        if current > times[node]:
            continue
        for prev, cost in graph.reverse_edges[node]:
            candidate = current + cost
            if candidate < times[prev]:
                times[prev] = candidate
                heapq.heappush(heap, (candidate, prev))
    return times


def commute_minutes(
    graph: TransitGraph, places: Sequence[Place], work_lat: float, work_lng: float
) -> dict[str, int]:
    """동마다 직장까지의 통근 시간(분)."""
    work_x, work_y = to_xy(work_lat, work_lng)
    times = times_to(graph, work_x, work_y)
    result = {}
    for place in places:
        x, y = to_xy(place.latitude, place.longitude)
        best = walk_minutes(math.dist((x, y), (work_x, work_y)))
        for stop, meters in graph.nearby_stops(x, y, ACCESS_RADIUS_M):
            for node, wait in graph.ride_nodes.get(stop, []):
                best = min(best, walk_minutes(meters) + wait + times[node])
        result[place.code] = round_minutes(best)
    return result


async def load_graph(conn: AsyncConnection) -> tuple[TransitGraph, list[Place]]:
    """DB에서 노선 지도와 동 중심점을 읽어 계산 준비를 한다. 그래프 만들기는 스레드에서 한다."""
    lines = [
        LineRow(r.line_id, r.mode, None if r.headway_min is None else float(r.headway_min))
        for r in await conn.execute(
            select(TransitLine.line_id, TransitLine.mode, TransitLine.headway_min)
        )
    ]
    stops = [
        StopRow(r.stop_id, float(r.latitude), float(r.longitude))
        for r in await conn.execute(
            select(TransitStop.stop_id, TransitStop.latitude, TransitStop.longitude)
        )
    ]
    links = [
        LinkRow(r.line_id, r.from_stop_id, r.to_stop_id, float(r.minutes))
        for r in await conn.execute(
            select(
                TransitLink.line_id,
                TransitLink.from_stop_id,
                TransitLink.to_stop_id,
                TransitLink.minutes,
            )
        )
    ]
    places = [
        Place(r.bjd_code, float(r.latitude), float(r.longitude))
        for r in await conn.execute(
            select(RegionDong.bjd_code, RegionDong.latitude, RegionDong.longitude)
            .where(RegionDong.latitude.is_not(None), RegionDong.longitude.is_not(None))
            .order_by(RegionDong.bjd_code)
        )
    ]
    if not stops:
        raise ValueError("transit_stops가 비어 있습니다. load_tables로 노선 지도를 먼저 넣으세요.")
    graph = await asyncio.to_thread(build_graph, lines, stops, links)
    return graph, places


# ---------------------------------------------------------------- 캐시


def cell_of(latitude: float, longitude: float) -> tuple[int, int]:
    """좌표가 든 500m 칸 번호."""
    x, y = to_xy(latitude, longitude)
    return math.floor(x / CELL_M), math.floor(y / CELL_M)


def cell_center(cell: tuple[int, int]) -> tuple[float, float]:
    """칸 중심점의 (위도, 경도)."""
    lng, lat = _to_latlng.transform((cell[0] + 0.5) * CELL_M, (cell[1] + 0.5) * CELL_M)
    return lat, lng


def cache_key(cell: tuple[int, int]) -> str:
    return f"{CACHE_PREFIX}{cell[0]}:{cell[1]}"


async def _read_cache(valkey: Redis, key: str) -> dict[str, int] | None:
    try:
        cached = await valkey.get(key)
    except RedisError as e:
        logger.warning("통근 캐시 읽기 실패, 캐시 없이 계산(%s)", type(e).__name__)
        return None
    return json.loads(cached) if cached else None


async def _write_cache(valkey: Redis, key: str, minutes: dict[str, int]) -> None:
    try:
        await valkey.set(key, json.dumps(minutes, separators=(",", ":")), ex=CACHE_TTL_SEC)
    except RedisError as e:
        logger.warning("통근 캐시 저장 실패(%s)", type(e).__name__)


async def get_commute_minutes(
    conn: AsyncConnection, valkey: Redis, work_lat: float, work_lng: float
) -> dict[str, int]:
    """직장 칸 기준 동마다의 통근 시간(분). 캐시에 있으면 그대로, 없으면 계산해서 넣는다."""
    cell = cell_of(work_lat, work_lng)
    key = cache_key(cell)
    cached = await _read_cache(valkey, key)
    if cached is not None:
        return cached

    graph, places = await load_graph(conn)
    center_lat, center_lng = cell_center(cell)
    minutes = await asyncio.to_thread(commute_minutes, graph, places, center_lat, center_lng)
    await _write_cache(valkey, key, minutes)
    return minutes


async def clear_commute_cache(valkey: Redis) -> int:
    """`commute:*` 캐시를 모두 지우고 지운 수를 돌려준다. 노선 지도를 다시 넣은 뒤 부른다."""
    keys = [key async for key in valkey.scan_iter(match=f"{CACHE_PREFIX}*", count=500)]
    for i in range(0, len(keys), 500):
        await valkey.delete(*keys[i : i + 500])
    return len(keys)
