"""버스 노선 지도 만들기 테스트. 실제 응답 대신 작은 가짜 응답으로 검증한다."""

import csv
import json

import pytest

from app.domains.housing.batch.build_bus_network import (
    BusLine,
    average_speed,
    build_network,
    load_routes,
    parse_line,
    parse_stations,
    write_csvs,
)

LINE = BusLine("100", "100", 6.0)


def stop(seq, station, dist, speed, lat=37.5, lng=127.0, name=None):
    return {
        "seq": str(seq),
        "station": station,
        "stationNm": name or f"정류소{station}",
        "gpsY": str(lat),
        "gpsX": str(lng),
        "fullSectDist": str(dist),
        "sectSpd": str(speed),
    }


@pytest.mark.parametrize(("term", "expected"), [("6", 6.0), ("0", None), ("", None), (None, None)])
def test_parse_line_keeps_positive_headway_only(term, expected):
    line = parse_line({"busRouteId": 100100001, "busRouteNm": "272", "term": term})
    assert line == BusLine("100100001", "272", expected)


def test_parse_stations_orders_by_seq_and_computes_minutes():
    # Arrange: 순서가 섞여 온다. 순번 1은 속도 0
    items = [stop(2, "B", 600, 18), stop(1, "A", 0, 0), stop(3, "C", 500, 0)]

    # Act
    route = parse_stations(LINE, items)

    # Assert: 600m ÷ 18km/h = 2분, 속도 0인 구간은 추정할 수 있게 비워 둔다
    assert [(h.station.station_id, h.minutes, h.distance_m) for h in route.hops] == [
        ("A", None, None),
        ("B", pytest.approx(2.0), 600),
        ("C", None, 500),
    ]


def test_parse_stations_drops_stop_without_coordinates():
    items = [stop(1, "A", 0, 0), {**stop(2, "B", 600, 18), "gpsY": ""}, stop(3, "C", 600, 18)]

    route = parse_stations(LINE, items)

    assert [h.station.station_id for h in route.hops] == ["A", "C"]


def test_average_speed_uses_segments_with_speed_only():
    route = parse_stations(
        LINE,
        [stop(1, "A", 0, 0), stop(2, "B", 1000, 20), stop(3, "C", 1000, 30), stop(4, "D", 9, 0)],
    )

    # 2km를 3분 + 2분 = 5분에 간다 → 시속 24km
    assert average_speed([route]) == pytest.approx(24.0)


def test_build_network_links_one_way_and_skips_outside_seoul():
    # Arrange: A(서울) → B(밖) → C(서울) → D(밖, 끝)
    route = parse_stations(
        LINE,
        [stop(1, "A", 0, 0), stop(2, "B", 600, 18), stop(3, "C", 600, 18), stop(4, "D", 600, 18)],
    )

    # Act
    lines, links, stations, speed = build_network([route], in_seoul={"A", "C"})

    # Assert: A → C = 2분 + 2분 + 빠진 정류소 정차 0.5분, 한 방향만
    assert [(x.line_name, x.from_id, x.to_id, x.minutes, x.distance_m) for x in links] == [
        ("100", "A", "C", 4.5, 1200)
    ]
    assert lines == [LINE]
    assert sorted(stations) == ["A", "C"]
    assert speed == pytest.approx(18.0)


def test_build_network_drops_line_without_links():
    inside = parse_stations(LINE, [stop(1, "A", 0, 0), stop(2, "B", 600, 18)])
    outside = parse_stations(
        BusLine("200", "200", None), [stop(1, "X", 0, 0), stop(2, "Y", 600, 18)]
    )

    lines, _, _, _ = build_network([inside, outside], in_seoul={"A", "B"})

    assert [line.route_id for line in lines] == ["100"]


def write_json(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"msgHeader": {"headerCd": "0"}, "msgBody": {"itemList": items}}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_load_routes_skips_lines_not_downloaded_yet_and_non_commute(tmp_path):
    # Arrange: 출퇴근 노선 2개 중 1개만 정류소 목록이 있고, 경기 노선(8)은 뺀다
    write_json(
        tmp_path / "route_list" / "1.json",
        [
            {"busRouteId": "100", "busRouteNm": "100", "term": "5", "routeType": "3"},
            {"busRouteId": "200", "busRouteNm": "200", "term": "5", "routeType": "4"},
            {"busRouteId": "300", "busRouteNm": "1000고양", "term": "5", "routeType": "8"},
        ],
    )
    for route_id in ("100", "300"):
        write_json(
            tmp_path / "stations" / f"{route_id}.json", [stop(1, "A", 0, 0), stop(2, "B", 600, 18)]
        )

    # Act
    routes = load_routes(tmp_path)

    # Assert
    assert [r.line.route_id for r in routes] == ["100"]


def test_write_csvs_adds_bus_prefix(tmp_path):
    # Arrange
    route = parse_stations(
        LINE, [stop(1, "A", 0, 0, 37.1, 127.1, "시청"), stop(2, "B", 600, 18, 37.2, 127.2)]
    )
    lines, links, stations, _ = build_network([route], in_seoul={"A", "B"})

    # Act
    write_csvs(lines, links, stations, tmp_path)

    # Assert
    def read(name):
        with (tmp_path / name).open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    assert read("bus_lines.csv") == [
        {"line_id": "BUS:100", "mode": "BUS", "line_name": "100", "headway_min": "6.0"}
    ]
    assert read("bus_stops.csv")[0] == {
        "stop_id": "BUS:A",
        "mode": "BUS",
        "stop_name": "시청",
        "latitude": "37.100000",
        "longitude": "127.100000",
    }
    assert read("bus_links.csv") == [
        {
            "line_id": "BUS:100",
            "from_stop_id": "BUS:A",
            "to_stop_id": "BUS:B",
            "minutes": "2.00",
            "distance_m": "600",
            "is_estimated": "false",
        }
    ]
