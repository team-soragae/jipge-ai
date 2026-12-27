"""법정동 마스터 만들기 테스트. 원본 파일 대신 작은 가짜 파일을 만들어 검증한다."""

import csv
import json

import pytest
import shapefile
from openpyxl import Workbook

from app.domains.housing.batch.build_region_dongs import (
    AdmMapping,
    RegionDong,
    build_region_dongs,
    find_latest,
    is_seoul_dong_code,
    load_adm_mapping,
    load_centroids,
    load_seoul_dongs,
    parse_adm_mapping,
    write_csv,
)

KIKMIX_HEADER = (
    "행정동코드",
    "시도명",
    "시군구명",
    "읍면동명",
    "법정동코드",
    "동리명",
    "생성일자",
    "말소일자",
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("1111010100", True),  # 서울 종로구 청운동
        ("1100000000", False),  # 서울특별시
        ("1111000000", False),  # 종로구
        ("4111110100", False),  # 서울 밖
        ("1111010121", False),  # 리 단위
        ("11110101", False),  # 자릿수 부족
    ],
)
def test_is_seoul_dong_code(code, expected):
    assert is_seoul_dong_code(code) is expected


def test_load_seoul_dongs_keeps_existing_seoul_dongs_only(tmp_path):
    # Arrange
    path = tmp_path / "bjd.txt"
    lines = [
        "법정동코드\t법정동명\t폐지여부",
        "1100000000\t서울특별시\t존재",
        "1111000000\t서울특별시 종로구\t존재",
        "1111010100\t서울특별시 종로구 청운동\t존재",
        "1144012700\t서울특별시 마포구 합정동\t존재",
        "1111099900\t서울특별시 종로구 없어진동\t폐지",
        "4111110100\t경기도 수원시 장안구 파장동\t존재",
    ]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="cp949", newline="")

    # Act
    dongs = load_seoul_dongs(path)

    # Assert
    assert dongs == [
        RegionDong(bjd_code="1111010100", gu_code="11110", gu_name="종로구", dong_name="청운동"),
        RegionDong(bjd_code="1144012700", gu_code="11440", gu_name="마포구", dong_name="합정동"),
    ]


def test_parse_adm_mapping_groups_active_rows():
    rows = [
        ("1111000000", "서울특별시", "종로구", None, "1111000000", "종로구", "19880423", None),
        (
            "1111051500",
            "서울특별시",
            "종로구",
            "청운효자동",
            "1111010100",
            "청운동",
            "20081101",
            None,
        ),
        ("1111053000", "서울특별시", "종로구", "사직동", "1111011500", "내수동", "20081101", None),
        ("1111054000", "서울특별시", "종로구", "삼청동", "1111011500", "내수동", "20081101", None),
        (
            "1111059900",
            "서울특별시",
            "종로구",
            "옛날동",
            "1111010100",
            "청운동",
            "19880423",
            "20081101",
        ),
        ("4111151000", "경기도", "수원시", "파장동", "4111110100", "파장동", "19880423", None),
    ]

    mapping = parse_adm_mapping(rows)

    assert mapping.codes == {
        "1111010100": ["1111051500"],  # 말소된 행정동은 빠진다
        "1111011500": ["1111053000", "1111054000"],  # 여러 행정동이면 모두 담는다
    }
    # 이름도 같은 규칙으로 모은다 (직장 위치를 행정동 이름으로 찾을 때 씀)
    assert mapping.names == {
        "1111010100": ["청운효자동"],
        "1111011500": ["사직동", "삼청동"],
    }


def test_load_adm_mapping_reads_first_sheet(tmp_path):
    path = tmp_path / "KIKmix.20261111.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(KIKMIX_HEADER)
    sheet.append(
        ("1144068000", "서울특별시", "마포구", "합정동", "1144012700", "합정동", "20081101", None)
    )
    workbook.save(path)

    assert load_adm_mapping(path) == AdmMapping(
        codes={"1144012700": ["1144068000"]}, names={"1144012700": ["합정동"]}
    )


def test_load_centroids_converts_to_latlng(tmp_path):
    # Arrange: EPSG:5186 원점(200000, 600000)이 가운데인 사각형 → 경도 127, 위도 38
    path = tmp_path / "boundary"
    with shapefile.Writer(str(path), shapeType=shapefile.POLYGON, encoding="euc-kr") as writer:
        writer.field("EMD_CD", "C", size=8)
        square = [(199900, 599900), (199900, 600100), (200100, 600100), (200100, 599900)]
        writer.poly([square + [square[0]]])
        writer.record("11440127")

    # Act
    centroids = load_centroids(path.with_suffix(".shp"))

    # Assert
    lat, lng = centroids["1144012700"]
    assert lat == pytest.approx(38.0, abs=1e-6)
    assert lng == pytest.approx(127.0, abs=1e-6)


def test_build_region_dongs_leaves_missing_values_empty(caplog):
    dongs = [
        RegionDong(bjd_code="1111010100", gu_code="11110", gu_name="종로구", dong_name="청운동"),
        RegionDong(bjd_code="1144012700", gu_code="11440", gu_name="마포구", dong_name="합정동"),
    ]

    result = build_region_dongs(
        dongs,
        adm_mapping=AdmMapping(
            codes={"1111010100": ["1111051500"]}, names={"1111010100": ["청운효자동"]}
        ),
        centroids={"1144012700": (37.55, 126.91)},
    )

    assert result[0].adm_codes == ["1111051500"]
    assert result[0].adm_names == ["청운효자동"]
    assert result[0].latitude is None
    assert result[1].adm_codes == []
    assert (result[1].latitude, result[1].longitude) == (37.55, 126.91)
    assert "행정동 매핑 없음: 1144012700" in caplog.text
    assert "중심 좌표 없음: 1111010100" in caplog.text


def test_write_csv(tmp_path):
    path = tmp_path / "out" / "region_dongs.csv"
    dongs = [
        RegionDong(
            bjd_code="1144012700",
            gu_code="11440",
            gu_name="마포구",
            dong_name="합정동",
            latitude=37.5,
            longitude=126.9,
            adm_codes=["1144068000"],
            adm_names=["합정동"],
        ),
        RegionDong(bjd_code="1111010100", gu_code="11110", gu_name="종로구", dong_name="청운동"),
    ]

    write_csv(dongs, path)

    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["latitude"] == "37.500000"
    assert json.loads(rows[0]["adm_codes"]) == ["1144068000"]
    assert json.loads(rows[0]["adm_names"]) == ["합정동"]
    assert rows[1]["latitude"] == ""
    assert json.loads(rows[1]["adm_codes"]) == []
    assert json.loads(rows[1]["adm_names"]) == []


def test_find_latest_picks_last_name(tmp_path):
    (tmp_path / "KIKmix.20260101.xlsx").touch()
    (tmp_path / "KIKmix.20261111.xlsx").touch()

    assert find_latest(tmp_path, "KIKmix.*.xlsx").name == "KIKmix.20261111.xlsx"


def test_find_latest_raises_when_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        find_latest(tmp_path, "KIKmix.*.xlsx")
