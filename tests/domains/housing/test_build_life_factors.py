"""생활 지표 점수 만들기 테스트. 원본 파일 대신 작은 가짜 데이터로 검증한다."""

import csv
import json
from collections import Counter
from datetime import date

import pytest
import shapefile
from pyproj import Transformer
from shapely.geometry import box

from app.domains.housing.batch.build_life_factors import (
    BOUNDARY_CRS,
    LATLNG_CRS,
    PARK_CRS,
    WALK_METERS,
    DongFactors,
    Point,
    build_life_factors,
    centroid_counts,
    count_in_areas,
    find_bjd_code,
    gu_crime_rates,
    gu_populations,
    is_bar,
    is_daily_store,
    is_park,
    is_zone_park,
    latest_park_shp,
    load_juso_index,
    load_parks,
    park_area_in_areas,
    percentile_scores,
    police_addresses,
    police_counts,
    score_dongs,
    store_points,
    walk_areas,
    write_csv,
)

# 서울 시청 부근의 EPSG:5186 좌표(미터). 가짜 동 경계를 여기에 만든다
ORIGIN_X, ORIGIN_Y = 198_000.0, 552_000.0
TO_LATLNG = Transformer.from_crs(BOUNDARY_CRS, LATLNG_CRS, always_xy=True)


def point_at(dx: float, dy: float) -> Point:
    """기준점에서 동쪽 dx, 북쪽 dy 미터 떨어진 곳의 Point."""
    lng, lat = TO_LATLNG.transform(ORIGIN_X + dx, ORIGIN_Y + dy)
    return Point(lat, lng)


def square(dx: float, size: float = 1000.0):
    """기준점에서 동쪽 dx 미터에 있는 한 변 size 미터의 정사각형 동 경계."""
    return box(ORIGIN_X + dx, ORIGIN_Y, ORIGIN_X + dx + size, ORIGIN_Y + size)


# ---------------------------------------------------------------------------
# 원본 고르기
# ---------------------------------------------------------------------------


def pop_row(code, gu, dong, total, sido="서울특별시", ri=""):
    return {
        "법정동코드": code,
        "시도명": sido,
        "시군구명": gu,
        "읍면동명": dong,
        "리명": ri,
        "계": str(total),
    }


def test_gu_populations_sums_seoul_dongs_by_gu():
    rows = [
        pop_row("1111010100", "종로구", "청운동", 2000),
        pop_row("1111010200", "종로구", "신교동", 1000),
        pop_row("1114010100", "중구", "무교동", 500),
        pop_row("1111000000", "종로구", "", 3000),  # 구 합계 줄
        pop_row("4111110100", "수원시 장안구", "파장동", 9000, sido="경기도"),
    ]
    populations, gu_codes = gu_populations(rows)
    assert populations == {"11110": 3000, "11140": 500}
    assert gu_codes == {"종로구": "11110", "중구": "11140"}


def test_gu_crime_rates_counts_five_crimes_per_1000():
    def row(group, kind, jongno, jung):
        return {
            "범죄대분류": group,
            "범죄중분류": kind,
            "서울 종로구": jongno,
            "서울 중구": jung,
            "부산 중구": "99",
        }

    rows = [
        row("강력범죄", "살인기수", "1", "0"),
        row("강력범죄", "강제추행", "2", "1"),
        row("강력범죄", "방화", "50", "50"),  # 5대 범죄 아님
        row("절도범죄", "절도범죄", "3", "2"),
        row("폭력범죄", "폭행", "4", "2"),
        row("지능범죄", "사기", "70", "70"),  # 5대 범죄 아님
    ]
    rates = gu_crime_rates(
        rows, {"11110": 2000, "11140": 500}, {"종로구": "11110", "중구": "11140"}
    )
    assert rates == {"11110": 5.0, "11140": 10.0}


@pytest.mark.parametrize(
    ("group", "kind", "expected"),
    [
        ("UQT200", "UQT210", True),  # 어린이공원
        ("UQT200", "UQT220", True),  # 근린공원
        ("UQT200", "UQT290", True),  # 공원시설 기타
        ("UQT200", "UQT230", False),  # 도시자연공원
        ("UQT200", "UQT240", False),  # 묘지공원
        ("UQT300", "UQT310", False),  # 완충녹지
    ],
)
def test_is_park(group, kind, expected):
    assert is_park({"LCLAS_CL": group, "MLSFC_CL": kind}) is expected


def write_park_shp(path, parks):
    """(대분류, 중분류, EPSG:5186 도형) 목록을 공원 SHP(EPSG:5174)로 쓴다."""
    to_park = Transformer.from_crs(BOUNDARY_CRS, PARK_CRS, always_xy=True)
    path.parent.mkdir(parents=True)
    with shapefile.Writer(str(path), shapeType=shapefile.POLYGON, encoding="cp949") as writer:
        writer.field("LCLAS_CL", "C", 10)
        writer.field("MLSFC_CL", "C", 10)
        for group, kind, geom in parks:
            ring = [to_park.transform(x, y) for x, y in geom.exterior.coords]
            writer.poly([ring])
            writer.record(group, kind)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("강변공원(여의도지구)", True),
        ("강변공원((광나루지구))", True),
        ("기타공원(올림픽공원)", True),
        ("근린공원(보라매)", False),  # 도시계획시설 공원에 이미 있다
        ("도시자연공원(청계산<시공원>)", False),
    ],
)
def test_is_zone_park(label, expected):
    assert is_zone_park({"LABEL": label}) is expected


def write_zone_park_shp(path, parks):
    """(LABEL, EPSG:5186 도형) 목록을 보충 공원 SHP(EPSG:5174)로 쓴다."""
    to_park = Transformer.from_crs(BOUNDARY_CRS, PARK_CRS, always_xy=True)
    path.parent.mkdir(parents=True)
    with shapefile.Writer(str(path), shapeType=shapefile.POLYGON, encoding="cp949") as writer:
        writer.field("LABEL", "C", 50)
        for label, geom in parks:
            ring = [to_park.transform(x, y) for x, y in geom.exterior.coords]
            writer.poly([ring])
            writer.record(label)


def test_load_parks_converts_crs_and_merges_overlaps(tmp_path):
    shp = tmp_path / "park_area" / "UQ153_202609" / "shp파일" / "UPIS_C_UQ153.shp"
    write_park_shp(
        shp,
        [
            ("UQT200", "UQT220", box(ORIGIN_X, ORIGIN_Y, ORIGIN_X + 100, ORIGIN_Y + 100)),
            ("UQT200", "UQT210", box(ORIGIN_X + 50, ORIGIN_Y, ORIGIN_X + 150, ORIGIN_Y + 100)),
            ("UQT200", "UQT230", box(ORIGIN_X + 500, ORIGIN_Y, ORIGIN_X + 600, ORIGIN_Y + 100)),
        ],
    )
    zone_shp = tmp_path / "park_area" / "UPIS_SHP_ZON216" / "UPIS_SHP_ZON216.shp"
    write_zone_park_shp(
        zone_shp,
        [
            # 도시계획시설 공원과 반쯤 겹친다
            ("기타공원(올림픽공원)", box(ORIGIN_X + 100, ORIGIN_Y, ORIGIN_X + 200, ORIGIN_Y + 100)),
            ("강변공원(여의도)", box(ORIGIN_X + 1000, ORIGIN_Y, ORIGIN_X + 1100, ORIGIN_Y + 50)),
            ("근린공원(보라매)", box(ORIGIN_X + 2000, ORIGIN_Y, ORIGIN_X + 2100, ORIGIN_Y + 100)),
        ],
    )
    parks = sorted(load_parks(shp, zone_shp), key=lambda g: g.bounds[0])
    # 겹친 세 공원은 하나로(겹친 곳은 한 번만), 도시자연공원·보충 파일의 근린공원은 뺀다
    assert len(parks) == 2
    assert parks[0].area == pytest.approx(20_000, rel=1e-3)
    assert parks[0].bounds[0] == pytest.approx(ORIGIN_X, abs=0.5)
    assert parks[1].area == pytest.approx(5_000, rel=1e-3)


def test_latest_park_shp_uses_year_month_in_folder_name(tmp_path):
    park_dir = tmp_path / "park_area"
    for folder in (
        "UQ153_도시계획시설(공간시설)_202602",
        "533_UQ153_도시계획시설(공간시설)_202609",
    ):
        (park_dir / folder / "shp파일").mkdir(parents=True)
        (park_dir / folder / "shp파일" / "UPIS_C_UQ153.shp").touch()
    assert latest_park_shp(park_dir).parts[-3].endswith("202609")


@pytest.mark.parametrize(
    ("group", "kind", "expected"),
    [
        ("종합 소매", "편의점", True),
        ("종합 소매", "슈퍼마켓", True),
        ("의약·화장품 소매", "약국", True),
        ("세탁", "세탁소", True),
        ("의원", "내과/소아과 의원", True),
        ("의원", "치과의원", True),
        ("의원", "성형외과 의원", False),
        ("의원", "피부/비뇨기과 의원", False),
        ("의원", "방사선 진단/병리 검사 의원", False),
        ("병원", "치과병원", False),
        ("한식", "백반/한정식", False),
    ],
)
def test_is_daily_store(group, kind, expected):
    assert is_daily_store({"상권업종중분류명": group, "상권업종소분류명": kind}) is expected


def test_store_points_keeps_bars_with_is_bar():
    def row(group, kind):
        return {
            "상권업종중분류명": group,
            "상권업종소분류명": kind,
            "위도": "37.5",
            "경도": "127.0",
        }

    rows = [
        row("주점", "요리 주점"),
        row("주점", "일반 유흥 주점"),
        row("종합 소매", "편의점"),
        row("한식", "백반/한정식"),
    ]
    assert is_bar(rows[0]) and not is_bar(rows[2])
    assert len(store_points(rows, keep=is_bar)) == 2
    assert len(store_points(rows)) == 1


# ---------------------------------------------------------------------------
# 경찰관서 주소 → 법정동
# ---------------------------------------------------------------------------

JUSO_LINES = [
    # 관리번호|법정동코드|시도|시군구|읍면동|...|도로명코드|도로명|지하|본번|부번|...
    "1|1114016200|서울특별시|중구|필동2가||0|1|0|111403|퇴계로49길|0|13|0|",
    "2|1114016500|서울특별시|중구|신당동||0|1|0|111404|다산로|0|248|0|",
    "3|1132010700|서울특별시|도봉구|도봉동||0|1|0|113201|도봉로169나길|0|4|0|",
    "4|1162010100|서울특별시|관악구|봉천동||0|1|0|116201|신원로|0|36|0|",
    "5|1123010100|서울특별시|동대문구|신설동||0|1|0|112301|사가정로2길|0|9|0|",
    # 같은 도로명·번호가 두 구에 있는 경우
    "6|1111010100|서울특별시|종로구|청운동||0|1|0|111101|같은로|0|1|0|",
    "7|1114010100|서울특별시|중구|무교동||0|1|0|111401|같은로|0|1|0|",
]


@pytest.fixture
def juso_index(tmp_path):
    path = tmp_path / "rnaddrkor_seoul.txt"
    path.write_text("\n".join(JUSO_LINES) + "\n", encoding="cp949")
    return load_juso_index(path)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("서울특별시 중구 퇴계로49길 13", "1114016200"),
        ("서울특별시 중구  다산로 248 (신당동, 신당파출소)", "1114016500"),
        ("서울특별시 도봉구 도봉로169나길 4 (도봉동)", "1132010700"),
        ("관악구 신원로 36", "1162010100"),  # 서울 없이 구부터
        ("서울시 동대문구 사가정로 2길 9", "1123010100"),  # "2길" 띄어쓰기
        ("서울 중구 같은로 1", "1114010100"),  # 구 이름으로 고른다
        ("서울 같은로 1", None),  # 구가 없어 둘 중 고를 수 없음
        ("서울특별시 중랑구 없는로 566", None),
    ],
)
def test_find_bjd_code(juso_index, address, expected):
    assert find_bjd_code(address, juso_index) == expected


def test_police_counts_reports_unmatched(juso_index):
    rows = [
        {"시도청": "서울청", "주소": "서울특별시 중구 퇴계로49길 13"},
        {"시도청": "서울청", "주소": "서울특별시 중구 퇴계로49길 13"},
        {"시도청": "서울청", "주소": "서울특별시 중랑구 없는로 566 "},
        {"시도청": "경기남부청", "주소": "서울특별시 중구 다산로 248"},  # 서울청이 아님
    ]
    counts, unmatched = police_counts(police_addresses(rows), juso_index)
    assert counts == Counter({"1114016200": 2})
    assert unmatched == ["서울특별시 중랑구 없는로 566"]


# ---------------------------------------------------------------------------
# 영역 안 세기와 점수
# ---------------------------------------------------------------------------


def test_walk_area_includes_points_within_800m_outside_boundary():
    areas = walk_areas({"A": square(0)})
    points = [
        point_at(500, 500),  # 동 안
        point_at(1000 + WALK_METERS - 50, 500),  # 경계 밖 750m
        point_at(1000 + WALK_METERS + 50, 500),  # 경계 밖 850m
    ]
    assert count_in_areas(areas, points) == {"A": 2}
    assert count_in_areas(areas, []) == {"A": 0}


def test_park_area_in_areas_counts_only_part_inside():
    areas = walk_areas({"A": square(0)})
    edge = 1000 + WALK_METERS  # 영역 동쪽 끝
    parks = [
        box(ORIGIN_X + 100, ORIGIN_Y + 100, ORIGIN_X + 200, ORIGIN_Y + 200),  # 안: 10,000㎡
        box(ORIGIN_X + edge - 50, ORIGIN_Y, ORIGIN_X + edge + 50, ORIGIN_Y + 100),  # 절반만 안
        box(ORIGIN_X + 5000, ORIGIN_Y, ORIGIN_X + 5100, ORIGIN_Y + 100),  # 밖
    ]
    assert park_area_in_areas(areas, parks)["A"] == pytest.approx(15_000, rel=1e-3)


def test_centroid_counts_uses_dong_center_within_walk_area():
    # B 중심은 A 경계에서 1000m(영역 밖), C 중심은 A 경계에서 300m(영역 안)
    boundaries = {"A": square(0), "B": square(1500), "C": square(1000, size=600)}
    areas = walk_areas({"A": boundaries["A"]})
    counts = centroid_counts(areas, boundaries, Counter({"A": 1, "B": 2, "C": 4, "Z": 9}))
    assert counts == {"A": 5}


def test_percentile_scores_ranks_with_ties():
    scores = percentile_scores({"a": 0.0, "b": 5.0, "c": 5.0, "d": 9.0})
    assert scores == {"a": 0.0, "b": 50.0, "c": 50.0, "d": 100.0}
    assert percentile_scores({"only": 3.0}) == {"only": 100.0}


def test_score_dongs_uses_density_and_averages_safety():
    dongs = [
        # 시설 수는 같아도 영역이 넓으면 밀도가 낮다. 범죄율·주점은 적을수록 높은 점수
        DongFactors("small", area_km2=1.0, gu_crime_rate=20.0, bar_count=10, store_count=10),
        DongFactors("large", area_km2=10.0, gu_crime_rate=5.0, police_count=5, store_count=10),
    ]
    scored = {d.bjd_code: d.scores for d in score_dongs(dongs)}
    assert scored["small"] == {"SAFETY": 0.0, "CONVENIENCE": 100.0, "PARK": 50.0}
    assert scored["large"] == {"SAFETY": 100.0, "CONVENIENCE": 0.0, "PARK": 50.0}


def test_build_life_factors_and_write_csv(tmp_path):
    boundaries = {"1111010100": square(0), "1111010200": square(5000)}
    dongs = build_life_factors(
        boundaries,
        crime_rates={"11110": 8.0},
        parks=[box(ORIGIN_X + 5500, ORIGIN_Y + 500, ORIGIN_X + 5550, ORIGIN_Y + 560)],
        stores=[point_at(300, 300)],
        bars=[point_at(400, 400)],
        police=Counter({"1111010200": 1}),
    )
    out = tmp_path / "life_factors.csv"
    write_csv(dongs, date(2026, 12, 17), out)

    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["bjd_code"] for r in rows] == ["1111010100", "1111010200"]
    first = rows[0]
    # 같은 구라 범죄는 50점. 주점은 첫 번째 동에만(0점), 경찰관서는 두 번째 동에만(0점)
    # 안전 = (50 × 50 + 10 × 0 + 17.29 × 0) ÷ 77.29 = 32.3
    assert json.loads(first["factor_scores"]) == {"SAFETY": 32.3, "CONVENIENCE": 100.0, "PARK": 0.0}
    assert first["factor_base_date"] == "2026-12-17"
    counts = ("gu_crime_rate", "bar_count", "police_count", "store_count")
    assert tuple(first[c] for c in counts) == ("8.0", "1", "0", "1")
    assert rows[1]["park_area_m2"] == "3000.0"


def test_build_life_factors_requires_crime_rate_for_every_gu():
    with pytest.raises(ValueError, match="11140"):
        build_life_factors(
            {"1114010100": square(0)},
            crime_rates={"11110": 8.0},
            parks=[],
            stores=[],
            bars=[],
            police=Counter(),
        )
