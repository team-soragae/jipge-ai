"""지하철 노선 지도 만들기 테스트. 원본 파일 대신 작은 가짜 행으로 검증한다."""

import csv

import pytest

from app.domains.housing.batch import build_subway_network as subway
from app.domains.housing.batch.build_subway_network import (
    Hop,
    Route,
    Station,
    StationIndex,
    build_network,
    file_paths,
    normalize_name,
    parse_minutes,
    path_links,
    write_csvs,
)

SPEED_KMH = 42.0


def station(station_id, name, line="1호선", lat=37.5, lng=127.0):
    return Station(station_id, name, line, lat, lng)


def master_row(station_id, name, line, lat=37.5, lng=127.0):
    return {"지하철역ID": station_id, "지하철역명": name, "호선": line, "위도": lat, "경도": lng}


def section_row(line_no, name, time, km):
    return {"호선": line_no, "역명": name, "소요시간": time, "역간거리(km)": km}


def links_by_pair(links):
    return {(link.line_name, link.from_id, link.to_id): link for link in links}


@pytest.mark.parametrize(
    ("name", "expected"),
    [("청량리(서울시립대입구)", "청량리"), ("미아사거리 ", "미아사거리"), ("서울역", "서울역")],
)
def test_normalize_name(name, expected):
    assert normalize_name(name) == expected


@pytest.mark.parametrize(("text", "expected"), [("00:00", 0), ("01:30", 1.5), ("02:20", 2 + 1 / 3)])
def test_parse_minutes(text, expected):
    assert parse_minutes(text) == pytest.approx(expected)


def test_station_index_prefers_line_then_falls_back_to_other_line():
    # Arrange: 창동은 4호선에만, 서울역은 1호선·4호선 둘 다 있다
    index = StationIndex(
        [
            station("0426", "서울역", "4호선"),
            station("0150", "서울역", "1호선"),
            station("0412", "창동", "4호선"),
        ]
    )

    # Act & Assert
    assert index.find("서울역", ("4호선",)).station_id == "0426"
    assert index.find("서울역", ("경부선",)).station_id == "0150"  # 없으면 ID가 작은 행
    assert index.find("창동", ("1호선", "경원선")).station_id == "0412"
    with pytest.raises(ValueError, match="없는 역"):
        index.find("없는역", ("1호선",))


def test_file_paths_reads_minutes_from_previous_row_and_average_speed():
    # Arrange
    index = StationIndex(
        [station("1", "가", "1호선"), station("2", "나", "1호선"), station("3", "다", "1호선")]
    )
    rows = [
        section_row("1", "가", "00:00", "0"),
        section_row("1", "나", "01:30", "1.2"),
        section_row("1", "다", "02:30", "1.8"),
    ]

    # Act
    paths, speed = file_paths(rows, index)

    # Assert: 3km를 4분에 간다 → 시속 45km
    assert [(h.station.name, h.minutes, h.distance_m) for h in paths[0].hops] == [
        ("가", None, None),
        ("나", 1.5, 1200),
        ("다", 2.5, 1800),
    ]
    assert speed == pytest.approx(45.0)


def test_file_paths_handles_renamed_station_and_branch():
    # Arrange: 4호선 당고개 = 역사마스터 불암산, 2호선 용답은 성수에서 갈라진다
    index = StationIndex(
        [
            station("0409", "불암산", "4호선"),
            station("0410", "상계", "4호선"),
            station("0211", "성수", "2호선"),
            station("0212", "건대입구", "2호선"),
            station("0244", "용답", "2호선"),
        ]
    )
    rows = [
        section_row("4", "당고개", "00:00", "0"),
        section_row("4", "상계", "01:30", "1.2"),
        section_row("2", "성수", "00:00", "0"),
        section_row("2", "건대입구", "01:30", "1.0"),
        section_row("2", "용답", "03:00", "2.3"),
    ]

    # Act
    paths, _ = file_paths(rows, index)

    # Assert
    summary = [(p.line_name, [h.station.name for h in p.hops]) for p in paths]
    assert summary == [
        ("4호선", ["불암산", "상계"]),
        ("2호선", ["성수", "건대입구"]),
        ("2호선 성수지선", ["성수", "용답"]),
    ]
    assert paths[2].hops[1].minutes == 3.0


def test_file_paths_splits_eungam_loop_one_way():
    # Arrange: 6호선 응암 순환 뒤에 응암 → 새절이 이어진다
    names = ["응암", "역촌", "불광", "독바위", "연신내", "구산", "새절"]
    index = StationIndex([station(str(i), n, "6호선") for i, n in enumerate(names)])
    order = ["응암", "역촌", "불광", "독바위", "연신내", "구산", "응암", "새절"]
    rows = [section_row("6", n, "00:00" if i == 0 else "01:00", "1") for i, n in enumerate(order)]

    # Act
    paths, _ = file_paths(rows, index)

    # Assert
    assert [(p.one_way, [h.station.name for h in p.hops]) for p in paths] == [
        (True, order[:7]),
        (False, ["응암", "새절"]),
    ]
    assert paths[1].hops[0].minutes is None  # 떼어 낸 줄기의 첫 칸은 출발역


def test_path_links_makes_both_directions_or_one_way():
    a, b = station("1", "가"), station("2", "나")
    hops = [Hop(a, None, None), Hop(b, 2.0, 1500)]

    both = path_links(Route("1호선", hops), SPEED_KMH, {"1", "2"})
    one = path_links(Route("6호선", hops, one_way=True), SPEED_KMH, {"1", "2"})

    assert [(x.from_id, x.to_id, x.minutes, x.distance_m, x.is_estimated) for x in both] == [
        ("1", "2", 2.0, 1500, False),
        ("2", "1", 2.0, 1500, False),
    ]
    assert [(x.from_id, x.to_id) for x in one] == [("1", "2")]


def test_path_links_skips_stations_outside_seoul():
    # Arrange: 가(서울) → 나(밖) → 다(밖) → 라(서울) → 마(밖, 끝 역)
    stations = [station(str(i), n) for i, n in enumerate("가나다라마")]
    hops = [Hop(stations[0], None, None)] + [Hop(s, 2.0, 1000) for s in stations[1:]]

    # Act
    links = path_links(Route("7호선", hops), SPEED_KMH, {"0", "3"})

    # Assert: 가 → 라 = 구간 3개 6분 + 빠진 역 2개 정차 1분, 끝의 서울 밖 역은 빠진다
    assert [(x.from_id, x.to_id, x.minutes, x.distance_m) for x in links] == [
        ("0", "3", 7.0, 3000),
        ("3", "0", 7.0, 3000),
    ]


def test_path_links_estimates_missing_minutes_from_distance():
    # Arrange: 위도 0.01도 ≈ 1,112m
    a = station("1", "가", lat=37.50)
    b = station("2", "나", lat=37.51)
    path = Route("9호선", [Hop(a, None, None), Hop(b, None, None)])

    # Act
    link = path_links(path, SPEED_KMH, {"1", "2"})[0]

    # Assert
    assert link.is_estimated is True
    assert link.distance_m == pytest.approx(1112, abs=1)
    assert link.minutes == pytest.approx(1112 / 1000 / SPEED_KMH * 60, abs=0.01)


def test_build_network_combines_all_sources(monkeypatch):
    # Arrange: 1~8호선 파일 1개 노선, 손으로 적은 노선 1개, ID 순서 노선 1개
    monkeypatch.setattr(subway, "MANUAL_LINES", {"경춘선": (("경춘선",), (("상봉", "신내"),))})
    monkeypatch.setattr(subway, "ID_ORDER_LINES", {"신림선": ("신림선",)})
    master = [
        master_row("0150", "서울역", "1호선"),
        master_row("0151", "시청", "1호선", lat=37.51),
        master_row("2720", "상봉(시외버스터미널)", "7호선", lat=37.6),
        master_row("1311", "신내", "경춘선", lat=37.61),
        master_row("4402", "대방", "신림선", lat=37.4),
        master_row("4401", "샛강", "신림선", lat=37.41),
        master_row("9999", "서울밖역", "경춘선"),
    ]
    sections = [section_row("1", "서울역", "00:00", "0"), section_row("1", "시청", "02:00", "1.1")]

    # Act
    links, stations, speed = build_network(
        master, sections, in_seoul={"0150", "0151", "2720", "1311", "4401", "4402"}
    )

    # Assert
    pairs = links_by_pair(links)
    assert pairs[("1호선", "0150", "0151")].minutes == 2.0
    assert pairs[("경춘선", "2720", "1311")].is_estimated is True  # 상봉은 7호선 행을 쓴다
    assert ("신림선", "4401", "4402") in pairs  # 역 ID 순서: 샛강 → 대방
    assert len(links) == 6
    assert sorted(stations) == ["0150", "0151", "1311", "2720", "4401", "4402"]
    assert speed == pytest.approx(1.1 / (2 / 60))


def test_write_csvs_adds_subway_prefix(tmp_path):
    # Arrange
    links = [subway.Link("2호선", "0201", "0202", 1.5, 1000, False)]
    stations = {
        "0201": station("0201", "시청", "2호선", 37.565715, 126.977088),
        "0202": station("0202", "을지로입구", "2호선", 37.566014, 126.982618),
    }

    # Act
    write_csvs(links, stations, tmp_path)

    # Assert
    def read(name):
        with (tmp_path / name).open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    assert read("subway_lines.csv") == [
        {"line_id": "SUBWAY:2호선", "mode": "SUBWAY", "line_name": "2호선", "headway_min": ""}
    ]
    assert read("subway_stops.csv")[0] == {
        "stop_id": "SUBWAY:0201",
        "mode": "SUBWAY",
        "stop_name": "시청",
        "latitude": "37.565715",
        "longitude": "126.977088",
    }
    assert read("subway_links.csv") == [
        {
            "line_id": "SUBWAY:2호선",
            "from_stop_id": "SUBWAY:0201",
            "to_stop_id": "SUBWAY:0202",
            "minutes": "1.50",
            "distance_m": "1000",
            "is_estimated": "false",
        }
    ]


def test_gtx_a_is_not_included():
    used = {line for lines in subway.ID_ORDER_LINES.values() for line in lines}
    used |= {line for lines, _ in subway.MANUAL_LINES.values() for line in lines}

    assert "수도권 광역급행철도" not in used
