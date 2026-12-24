"""통근 계산용 지하철 노선 지도 만들기. (ai #40, 담당: 혜빈)

원본 파일 2개로 transit_lines·transit_stops·transit_links에 넣을 지하철 행을 CSV로 만든다.
DB에는 버스(5단계)까지 만든 뒤 한 번에 넣는다. (테이블 정의서 21~23절)

- 서울시 역사마스터 정보(서울 열린데이터광장): 역 ID, 역 이름, 호선, 위도·경도
- 서울교통공사 역간거리 및 소요시간(OA-12034): 1~8호선 역 순서, 역 사이 소요 시간·거리

규칙은 지역추천 설계서 4.4절을 따른다.
- 1~8호선은 소요시간 파일 값을 쓴다. 각 줄의 소요시간은 앞 줄 역에서 그 역까지의 시간이다.
- 그 밖의 노선은 역 좌표 사이 직선거리 ÷ 평균 속도로 추정한다(is_estimated).
  평균 속도는 1~8호선 파일 전체 거리 ÷ 전체 시간이다.
- 서울 경계 안의 역만 넣는다. 노선 중간의 서울 밖 역(예: 7호선 철산·광명사거리)은 빼고,
  앞뒤 서울 역을 바로 잇는다. 그 구간 시간은 빠진 구간 시간 + 빠진 역 정차 시간이다.
- 정차 시간은 구간 시간에 넣지 않는다. 통근을 계산할 때 역마다 30초를 더한다.
- 환승역은 노선마다 다른 역(행)이다. 같은 역 사이 환승은 통근 계산 때 만든다.
- GTX-A(역사마스터 "수도권 광역급행철도")는 넣지 않는다. 소요시간 데이터가 없어 속도를 크게
  틀리게 추정하고, 서울 안 역(삼성 등)의 개통 여부를 확인할 수 없어서다.

실행 예:
    uv run python -m app.domains.housing.batch.build_subway_network
"""

import argparse
import csv
import logging
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import shapefile
from pyproj import Transformer
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from app.core.logging import setup_logging

logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/subway")
STATION_PATTERN = "서울시 역사마스터 정보*.csv"
SECTION_PATTERN = "서울교통공사 역간거리 및 소요시간_*.csv"
BOUNDARY_DIR = Path("data/raw/umd_boundary")
BOUNDARY_PATTERN = "LSMD_ADM_SECT_UMD_11_*.shp"
OUT_DIR = Path("data/processed")

BOUNDARY_CRS = "EPSG:5186"  # 법정동 경계 SHP 좌표계
LATLNG_CRS = "EPSG:4326"
COORD_DECIMALS = 6  # transit_stops.latitude/longitude가 NUMERIC(9,6)
MINUTE_DECIMALS = 2  # transit_links.minutes가 NUMERIC(5,2)
DWELL_MIN = 0.5  # 역마다 정차 30초 (설계서 4.4 계산 값)
EARTH_RADIUS_M = 6_371_000

MODE = "SUBWAY"
ID_PREFIX = "SUBWAY:"

# 소요시간 파일 역 이름 → 역사마스터 역 이름 (설계서 4.4 "이름이 바뀐 역")
RENAMED = {("4", "당고개"): "불암산", ("6", "신내역"): "신내", ("7", "자양"): "뚝섬유원지"}

# 소요시간 파일에서 앞 줄이 아니라 다른 역에서 갈라지는 줄: (호선, 역) → (갈라지는 역, 노선 이름)
# 2호선 지선은 본선과 갈아타야 해서 다른 노선으로 둔다. 5호선 마천 방면은 같은 열차라 같은 노선이다.
BRANCHES = {
    ("2", "용답"): ("성수", "2호선 성수지선"),
    ("2", "도림천"): ("신도림", "2호선 신정지선"),
    ("5", "둔촌동"): ("강동", "5호선"),
}

# 한 방향만 잇는 구간: 6호선 응암 순환 (응암 → 역촌 → … → 구산 → 응암)
ONE_WAY = {"6": ("응암", "역촌", "불광", "독바위", "연신내", "구산", "응암")}

# 소요시간 파일이 없는 노선 중 순서를 손으로 적은 것 (설계서 4.4 "그 밖의 노선 역 순서")
# 노선 이름 → (역사마스터 호선 목록, 역 순서 목록).
# 역은 이 호선들에서 먼저 찾고, 없으면 다른 호선에서 찾는다.
MANUAL_LINES: dict[str, tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]] = {
    "1호선": (
        ("1호선", "경부선", "경원선", "경인선"),
        (
            (
                "서울역",
                "남영",
                "용산",
                "노량진",
                "대방",
                "신길",
                "영등포",
                "신도림",
                "구로",
                "가산디지털단지",
                "독산",
                "금천구청",
            ),
            (
                "청량리",
                "회기",
                "외대앞",
                "신이문",
                "석계",
                "광운대",
                "월계",
                "녹천",
                "창동",
                "방학",
                "도봉",
                "도봉산",
            ),
            ("구로", "구일", "개봉", "오류동", "온수"),
        ),
    ),
    "경의중앙선": (
        ("경의중앙선", "중앙선"),
        (
            (
                "수색",
                "디지털미디어시티",
                "가좌",
                "홍대입구",
                "서강대",
                "공덕",
                "효창공원앞",
                "용산",
                "이촌",
                "서빙고",
                "한남",
                "옥수",
                "응봉",
                "왕십리",
                "청량리",
                "회기",
                "중랑",
                "상봉",
                "망우",
                "양원",
            ),
            ("가좌", "신촌", "서울역"),
        ),
    ),
    "수인분당선": (
        ("분당선", "수인선"),
        (
            (
                "왕십리",
                "서울숲",
                "압구정로데오",
                "강남구청",
                "선정릉",
                "선릉",
                "한티",
                "도곡",
                "구룡",
                "개포동",
                "대모산입구",
                "수서",
                "복정",
            ),
        ),
    ),
    "경춘선": (("경춘선",), (("상봉", "망우", "신내"),)),
}

# 역 ID 순서로 잇는 노선: 노선 이름 → 역사마스터 호선 목록(이 순서로 이어 붙인다)
ID_ORDER_LINES = {
    "9호선": ("9호선", "9호선(연장)"),
    "신분당선": ("신분당선(연장2)", "신분당선"),
    "공항철도": ("공항철도1호선",),
    "신림선": ("신림선",),
    "우이신설선": ("우이신설선",),
}  # GTX-A("수도권 광역급행철도")는 넣지 않는다(위 설명)

LINE_COLUMNS = ["line_id", "mode", "line_name", "headway_min"]
STOP_COLUMNS = ["stop_id", "mode", "stop_name", "latitude", "longitude"]
LINK_COLUMNS = ["line_id", "from_stop_id", "to_stop_id", "minutes", "distance_m", "is_estimated"]


@dataclass(frozen=True)
class Station:
    station_id: str
    name: str  # 역사마스터 이름 그대로. 예: "청량리(서울시립대입구)"
    line: str  # 역사마스터 호선. 예: "1호선", "경부선"
    latitude: float
    longitude: float

    @property
    def key(self) -> str:
        return normalize_name(self.name)


@dataclass
class Hop:
    """노선 위에서 앞 역에서 이 역까지 한 칸."""

    station: Station
    minutes: float | None  # None이면 좌표로 추정한다
    distance_m: int | None


@dataclass(frozen=True)
class Link:
    line_name: str
    from_id: str
    to_id: str
    minutes: float
    distance_m: int | None
    is_estimated: bool


@dataclass
class Route:
    """한 노선의 한 줄기. 첫 칸은 출발역이라 minutes가 없다."""

    line_name: str
    hops: list[Hop]
    one_way: bool = False


def normalize_name(name: str) -> str:
    """괄호 안 부역명과 앞뒤 공백을 뺀다. 예: "청량리(서울시립대입구)" → "청량리" """
    return re.sub(r"\(.*?\)", "", name).strip()


def parse_minutes(text: str) -> float:
    """소요시간 "MM:SS"를 분으로 바꾼다. 예: "01:30" → 1.5"""
    minutes, seconds = text.strip().split(":")
    return int(minutes) + int(seconds) / 60


def find_latest(directory: Path, pattern: str) -> Path:
    """이름순으로 가장 마지막 파일을 고른다. (파일 이름에 날짜가 들어 있어 최신 파일이 된다)"""
    files = sorted(directory.glob(pattern))
    if not files:
        raise FileNotFoundError(f"{directory}에 {pattern} 파일이 없습니다.")
    return files[-1]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="cp949", newline="") as f:
        return list(csv.DictReader(f))


def load_stations(rows: Iterable[dict[str, str]]) -> list[Station]:
    return [
        Station(
            station_id=row["지하철역ID"].strip(),
            name=row["지하철역명"].strip(),
            line=row["호선"].strip(),
            latitude=float(row["위도"]),
            longitude=float(row["경도"]),
        )
        for row in rows
    ]


class StationIndex:
    """역 이름으로 역사마스터 행을 찾는다.

    역사마스터는 환승역을 일부 노선에만 적는다(예: 창동은 4호선에만 있다).
    그래서 노선의 호선 목록에서 먼저 찾고, 없으면 다른 호선의 같은 이름 역을 쓴다.
    같은 조건에 여러 행이면 역 ID가 가장 작은 행을 쓴다.
    """

    def __init__(self, stations: Iterable[Station]) -> None:
        self._by_key: dict[str, list[Station]] = {}
        for station in sorted(stations, key=lambda s: s.station_id):
            self._by_key.setdefault(station.key, []).append(station)

    def find(self, name: str, lines: Sequence[str]) -> Station:
        candidates = self._by_key.get(normalize_name(name))
        if not candidates:
            raise ValueError(f"역사마스터에 없는 역: {name}")
        for station in candidates:
            if station.line in lines:
                return station
        return candidates[0]


def file_paths(rows: Iterable[dict[str, str]], index: StationIndex) -> tuple[list[Route], float]:
    """1~8호선 소요시간 파일로 줄기를 만들고, 평균 속도(km/h)를 구한다."""
    paths: list[Route] = []
    current: Route | None = None
    by_line: dict[str, dict[str, Station]] = {}
    total_km = total_min = 0.0
    for row in rows:
        line_no = row["호선"].strip()
        line_name = f"{line_no}호선"
        raw_name = row["역명"].strip()
        name = RENAMED.get((line_no, raw_name), raw_name)
        station = index.find(name, (line_name,))
        km = float(row["역간거리(km)"])
        minutes = parse_minutes(row["소요시간"])
        seen = by_line.setdefault(line_no, {})

        if (line_no, raw_name) in BRANCHES:
            branch_from, branch_line = BRANCHES[(line_no, raw_name)]
            current = Route(branch_line, [Hop(seen[branch_from], None, None)])
            paths.append(current)
        elif current is None or minutes == 0 or current.line_name.split()[0] != line_name:
            current = Route(line_name, [])
            paths.append(current)

        if current.hops:
            current.hops.append(Hop(station, minutes, round(km * 1000)))
            total_km += km
            total_min += minutes
        else:
            current.hops.append(Hop(station, None, None))
        seen[normalize_name(name)] = station

    return split_one_way(paths), total_km / (total_min / 60)


def split_one_way(paths: list[Route]) -> list[Route]:
    """ONE_WAY 순서와 같은 구간을 한 방향 줄기로 떼어 낸다."""
    result: list[Route] = []
    for path in paths:
        loop = ONE_WAY.get(path.line_name.removesuffix("호선"))
        keys = [hop.station.key for hop in path.hops]
        start = find_sequence(keys, loop) if loop else -1
        if start < 0:
            result.append(path)
            continue
        end = start + len(loop) - 1
        head, body, tail = path.hops[: start + 1], path.hops[start : end + 1], path.hops[end:]
        body = [Hop(body[0].station, None, None), *body[1:]]
        tail = [Hop(tail[0].station, None, None), *tail[1:]]
        for hops, one_way in ((head, False), (body, True), (tail, False)):
            if len(hops) > 1:
                result.append(Route(path.line_name, hops, one_way))
    return result


def find_sequence(keys: list[str], sequence: Sequence[str]) -> int:
    for i in range(len(keys) - len(sequence) + 1):
        if tuple(keys[i : i + len(sequence)]) == tuple(sequence):
            return i
    return -1


def manual_paths(index: StationIndex) -> list[Route]:
    paths = []
    for line_name, (lines, sequences) in MANUAL_LINES.items():
        for names in sequences:
            hops = [Hop(index.find(name, lines), None, None) for name in names]
            paths.append(Route(line_name, hops))
    return paths


def id_order_paths(stations: Iterable[Station]) -> list[Route]:
    paths = []
    for line_name, lines in ID_ORDER_LINES.items():
        hops = []
        for line in lines:
            in_line = sorted((s for s in stations if s.line == line), key=lambda s: s.station_id)
            hops.extend(Hop(s, None, None) for s in in_line)
        paths.append(Route(line_name, hops))
    return paths


def distance_m(a: Station, b: Station) -> float:
    """두 역 사이 직선거리(m). 하버사인 공식."""
    lat1, lat2 = math.radians(a.latitude), math.radians(b.latitude)
    dlat = lat2 - lat1
    dlng = math.radians(b.longitude - a.longitude)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def fill_estimates(path: Route, speed_kmh: float) -> list[tuple[Hop, bool]]:
    """시간이 없는 칸을 직선거리 ÷ 평균 속도로 채운다. (칸, 추정 여부) 목록을 돌려준다."""
    filled = [(path.hops[0], False)]
    for prev, hop in zip(path.hops, path.hops[1:], strict=False):
        if hop.minutes is not None:
            filled.append((hop, False))
            continue
        meters = distance_m(prev.station, hop.station)
        minutes = meters / 1000 / speed_kmh * 60
        filled.append((Hop(hop.station, minutes, round(meters)), True))
    return filled


def path_links(path: Route, speed_kmh: float, in_seoul: set[str]) -> list[Link]:
    """줄기를 서울 안 역 사이 구간으로 바꾼다. 중간의 서울 밖 역은 건너뛰고 앞뒤를 잇는다."""
    links = []
    prev: Station | None = None
    minutes = 0.0
    meters: int | None = 0
    estimated = False
    skipped = 0
    for hop, hop_estimated in fill_estimates(path, speed_kmh):
        if prev is not None:
            minutes += hop.minutes or 0.0
            meters = None if meters is None or hop.distance_m is None else meters + hop.distance_m
            estimated = estimated or hop_estimated
        if hop.station.station_id not in in_seoul:
            if prev is not None:
                skipped += 1
            continue
        if prev is not None and prev.station_id != hop.station.station_id:
            total = round(minutes + skipped * DWELL_MIN, MINUTE_DECIMALS)
            pairs = (
                [(prev, hop.station)]
                if path.one_way
                else [(prev, hop.station), (hop.station, prev)]
            )
            links.extend(
                Link(path.line_name, a.station_id, b.station_id, total, meters, estimated)
                for a, b in pairs
            )
        prev, minutes, meters, estimated, skipped = hop.station, 0.0, 0, False, 0
    return links


def load_seoul_area(shp_path: Path):
    """법정동 경계를 합쳐 서울 경계를 만든다. (좌표계는 경계 SHP 그대로)"""
    with shapefile.Reader(str(shp_path), encoding="euc-kr") as reader:
        shapes = [shape(s.__geo_interface__) for s in reader.iterShapes()]
    return prep(unary_union(shapes))


def seoul_station_ids(stations: Iterable[Station], seoul_area) -> set[str]:
    to_boundary = Transformer.from_crs(LATLNG_CRS, BOUNDARY_CRS, always_xy=True)
    ids = set()
    for station in stations:
        x, y = to_boundary.transform(station.longitude, station.latitude)
        if seoul_area.contains(Point(x, y)):
            ids.add(station.station_id)
    return ids


def build_network(
    station_rows: Iterable[dict[str, str]],
    section_rows: Iterable[dict[str, str]],
    in_seoul: set[str] | None = None,
    seoul_area=None,
) -> tuple[list[Link], dict[str, Station], float]:
    """원본 행으로 구간 목록, 쓰인 역, 평균 속도를 만든다.

    in_seoul(서울 안 역 ID)을 주지 않으면 seoul_area로 판단한다.
    """
    stations = load_stations(station_rows)
    index = StationIndex(stations)
    paths, speed_kmh = file_paths(section_rows, index)
    paths += manual_paths(index) + id_order_paths(stations)
    if in_seoul is None:
        in_seoul = seoul_station_ids(stations, seoul_area)

    links: dict[tuple[str, str, str], Link] = {}
    for path in paths:
        for link in path_links(path, speed_kmh, in_seoul):
            links.setdefault((link.line_name, link.from_id, link.to_id), link)

    by_id = {s.station_id: s for s in stations}
    used = {sid for link in links.values() for sid in (link.from_id, link.to_id)}
    return list(links.values()), {sid: by_id[sid] for sid in sorted(used)}, speed_kmh


def write_csvs(links: list[Link], stations: dict[str, Station], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    line_names = sorted({link.line_name for link in links})
    with (out_dir / "subway_lines.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(LINE_COLUMNS)
        writer.writerows([ID_PREFIX + name, MODE, name, ""] for name in line_names)
    with (out_dir / "subway_stops.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(STOP_COLUMNS)
        writer.writerows(
            [
                ID_PREFIX + s.station_id,
                MODE,
                normalize_name(s.name),
                f"{s.latitude:.{COORD_DECIMALS}f}",
                f"{s.longitude:.{COORD_DECIMALS}f}",
            ]
            for s in stations.values()
        )
    with (out_dir / "subway_links.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(LINK_COLUMNS)
        writer.writerows(
            [
                ID_PREFIX + link.line_name,
                ID_PREFIX + link.from_id,
                ID_PREFIX + link.to_id,
                f"{link.minutes:.{MINUTE_DECIMALS}f}",
                "" if link.distance_m is None else link.distance_m,
                str(link.is_estimated).lower(),
            ]
            for link in links
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="통근 계산용 지하철 노선 지도 CSV 만들기")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help="CSV를 저장할 폴더")
    args = parser.parse_args()
    setup_logging()

    station_rows = read_csv(find_latest(RAW_DIR, STATION_PATTERN))
    section_rows = read_csv(find_latest(RAW_DIR, SECTION_PATTERN))
    seoul_area = load_seoul_area(find_latest(BOUNDARY_DIR, BOUNDARY_PATTERN))
    links, stations, speed_kmh = build_network(station_rows, section_rows, seoul_area=seoul_area)
    write_csvs(links, stations, args.out_dir)

    lines = {link.line_name for link in links}
    estimated = sum(1 for link in links if link.is_estimated)
    logger.info(
        "지하철 노선 %d개, 역 %d개, 구간 %d개(추정 %d) 저장: %s (평균 속도 시속 %.1fkm)",
        len(lines),
        len(stations),
        len(links),
        estimated,
        args.out_dir,
        speed_kmh,
    )


if __name__ == "__main__":
    main()
