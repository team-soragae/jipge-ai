"""통근 계산용 버스 노선 지도 만들기. (ai #40, 담당: 혜빈)

download_bus가 받은 응답 JSON으로 transit_lines·transit_stops·transit_links에 넣을 버스 행을
CSV로 만든다. DB에는 지하철 CSV와 함께 한 번에 넣는다. (테이블 정의서 21~23절)

규칙은 지역추천 설계서 4.4절을 따른다.
- 서울 출퇴근 노선만 쓴다(download_bus.COMMUTE_ROUTE_TYPES).
- 정류소는 노선 순번(seq) 순서로 한 방향으로만 잇는다. 버스는 가는 길과 오는 길 정류소가 다르다.
- 구간 시간 = 구간 거리(fullSectDist, m) ÷ 구간 속도(sectSpd, km/h).
  각 순번의 값은 앞 정류소에서 그 정류소까지의 구간이다. 순번 1(출발)은 속도가 0이다.
  중간에 속도가 0이거나 없으면 버스 전체 평균 속도로 추정한다(is_estimated).
- 배차간격(term, 분)은 노선의 headway_min에 넣는다. 0이거나 없으면 비운다(첫 대기 3분).
- 서울 경계 안 정류소만 넣고, 노선 중간의 서울 밖 정류소는 지하철과 같이 건너뛰어 잇는다.

실행 예:
    uv run python -m app.domains.housing.batch.build_bus_network
"""

import argparse
import csv
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.core.logging import setup_logging
from app.domains.housing.batch.build_subway_network import (
    BOUNDARY_DIR,
    BOUNDARY_PATTERN,
    COORD_DECIMALS,
    LINE_COLUMNS,
    LINK_COLUMNS,
    MINUTE_DECIMALS,
    STOP_COLUMNS,
    Hop,
    Link,
    Route,
    Station,
    find_latest,
    load_seoul_area,
    path_links,
    seoul_station_ids,
)
from app.domains.housing.batch.download_bus import OUT_DIR as RAW_DIR
from app.domains.housing.batch.download_bus import is_commute_route, parse_response

logger = logging.getLogger(__name__)

OUT_DIR = Path("data/processed")
MODE = "BUS"
ID_PREFIX = "BUS:"
NAME_MAX = 50  # transit_lines.line_name, transit_stops.stop_name이 VARCHAR(50)


@dataclass(frozen=True)
class BusLine:
    route_id: str
    name: str
    headway_min: float | None


@dataclass
class BusRoute:
    line: BusLine
    hops: list[Hop]


def to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_line(item: dict) -> BusLine:
    term = to_float(item.get("term"))
    return BusLine(
        route_id=str(item["busRouteId"]),
        name=str(item["busRouteNm"]).strip()[:NAME_MAX],
        headway_min=term if term and term > 0 else None,
    )


def parse_stations(line: BusLine, items: Iterable[dict]) -> BusRoute:
    """정류소 목록 응답을 순번 순서의 칸 목록으로 바꾼다. 좌표가 없는 정류소는 뺀다."""
    hops: list[Hop] = []
    for item in sorted(items, key=lambda i: int(i["seq"])):
        lat, lng = to_float(item.get("gpsY")), to_float(item.get("gpsX"))
        if not lat or not lng:
            logger.warning("좌표 없는 정류소 제외: %s %s", line.name, item.get("stationNm"))
            continue
        station = Station(
            station_id=str(item["station"]),
            name=str(item["stationNm"]).strip()[:NAME_MAX],
            line=line.route_id,
            latitude=lat,
            longitude=lng,
        )
        meters = to_float(item.get("fullSectDist"))
        speed = to_float(item.get("sectSpd"))
        if not hops:
            hops.append(Hop(station, None, None))
        elif meters is not None and speed:
            hops.append(Hop(station, meters / 1000 / speed * 60, round(meters)))
        else:
            hops.append(Hop(station, None, None if meters is None else round(meters)))
    return BusRoute(line, hops)


def average_speed(routes: Iterable[BusRoute]) -> float:
    """구간 속도가 있는 구간 전체의 평균 속도(km/h) = 전체 거리 ÷ 전체 시간."""
    meters = minutes = 0.0
    for route in routes:
        for hop in route.hops[1:]:
            if hop.minutes is not None and hop.distance_m is not None:
                meters += hop.distance_m
                minutes += hop.minutes
    if minutes == 0:
        raise ValueError("구간 속도가 있는 버스 구간이 없습니다.")
    return meters / 1000 / (minutes / 60)


def build_network(
    routes: list[BusRoute], in_seoul: set[str] | None = None, seoul_area=None
) -> tuple[list[BusLine], list[Link], dict[str, Station], float]:
    """노선 목록으로 노선, 구간, 쓰인 정류소, 평균 속도를 만든다.

    in_seoul(서울 안 정류소 ID)을 주지 않으면 seoul_area로 판단한다.
    """
    speed_kmh = average_speed(routes)
    stations = {hop.station.station_id: hop.station for r in routes for hop in r.hops}
    if in_seoul is None:
        in_seoul = seoul_station_ids(stations.values(), seoul_area)

    links: dict[tuple[str, str, str], Link] = {}
    for route in routes:
        path = Route(route.line.route_id, route.hops, one_way=True)
        for link in path_links(path, speed_kmh, in_seoul):
            links.setdefault((link.line_name, link.from_id, link.to_id), link)

    used_lines = {link.line_name for link in links.values()}
    lines = [r.line for r in routes if r.line.route_id in used_lines]
    used = {sid for link in links.values() for sid in (link.from_id, link.to_id)}
    return lines, list(links.values()), {sid: stations[sid] for sid in sorted(used)}, speed_kmh


def load_routes(month_dir: Path) -> list[BusRoute]:
    """받아 둔 응답을 읽는다. 정류소 목록을 아직 받지 않은 노선은 빼고 개수를 알린다."""
    lines: dict[str, BusLine] = {}
    for path in sorted((month_dir / "route_list").glob("*.json")):
        for item in parse_response(path.read_text(encoding="utf-8")):
            if not is_commute_route(item):
                continue
            line = parse_line(item)
            lines.setdefault(line.route_id, line)

    routes = []
    for route_id, line in sorted(lines.items()):
        path = month_dir / "stations" / f"{route_id}.json"
        if not path.exists():
            continue
        routes.append(parse_stations(line, parse_response(path.read_text(encoding="utf-8"))))
    missing = len(lines) - len(routes)
    if missing:
        logger.warning(
            "정류소 목록을 받지 않은 노선 %d개는 빠짐. download_bus를 다시 실행", missing
        )
    return routes


def latest_month_dir(raw_dir: Path) -> Path:
    dirs = sorted(p for p in raw_dir.glob("[0-9]" * 6) if p.is_dir())
    if not dirs:
        raise FileNotFoundError(f"{raw_dir}에 받은 버스 자료가 없습니다. download_bus를 먼저 실행")
    return dirs[-1]


def write_csvs(
    lines: list[BusLine], links: list[Link], stations: dict[str, Station], out_dir: Path
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "bus_lines.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(LINE_COLUMNS)
        writer.writerows(
            [
                ID_PREFIX + line.route_id,
                MODE,
                line.name,
                "" if line.headway_min is None else f"{line.headway_min:.1f}",
            ]
            for line in lines
        )
    with (out_dir / "bus_stops.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(STOP_COLUMNS)
        writer.writerows(
            [
                ID_PREFIX + s.station_id,
                MODE,
                s.name,
                f"{s.latitude:.{COORD_DECIMALS}f}",
                f"{s.longitude:.{COORD_DECIMALS}f}",
            ]
            for s in stations.values()
        )
    with (out_dir / "bus_links.csv").open("w", encoding="utf-8", newline="") as f:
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
    parser = argparse.ArgumentParser(description="통근 계산용 버스 노선 지도 CSV 만들기")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help="CSV를 저장할 폴더")
    args = parser.parse_args()
    setup_logging()

    month_dir = latest_month_dir(RAW_DIR)
    routes = load_routes(month_dir)
    seoul_area = load_seoul_area(find_latest(BOUNDARY_DIR, BOUNDARY_PATTERN))
    lines, links, stations, speed_kmh = build_network(routes, seoul_area=seoul_area)
    write_csvs(lines, links, stations, args.out_dir)

    estimated = sum(1 for link in links if link.is_estimated)
    logger.info(
        "버스 노선 %d개, 정류소 %d개, 구간 %d개(추정 %d) 저장: %s (%s 자료, 평균 속도 시속 %.1fkm)",
        len(lines),
        len(stations),
        len(links),
        estimated,
        args.out_dir,
        month_dir.name,
        speed_kmh,
    )


if __name__ == "__main__":
    main()
