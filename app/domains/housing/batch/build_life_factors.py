"""생활 지표 점수 만들기: 안전·편의시설·공원. (ai #37, 담당: 혜빈)

공공데이터 파일을 읽어 법정동마다 생활 지표 점수(region_dongs.factor_scores)를 CSV로 만든다.

- 범위: 동 경계를 800m(걸어서 약 10분) 넓힌 영역. 동 경계 바로 밖의 시설도 센다
- 밀도: 영역 안 시설 수(공원은 면적)를 영역 넓이(㎢)로 나눈다. 큰 동이 유리하지 않게 한다
- 점수: 서울 법정동 안의 순위(백분위)로 0~100. 값이 같으면 같은 점수다
- 안전(SAFETY): 행정안전부 지역안전지수 범죄 분야의 지표와 가중치를 따른 가중 평균
  - 구 범죄율(위해 50): 경찰청 5대 범죄(살인·강도·성폭력·절도·폭력) 건수 ÷ 주민등록인구
  - 주점(취약 10): 주점 밀도. 적을수록 높다
  - 경찰관서(경감 17.29): 지구대·파출소·치안센터 밀도
- 편의시설(CONVENIENCE): 편의점·슈퍼마켓·약국·세탁소·동네 의원 수
- 공원(PARK): 영역 안에 걸친 공원 면적. 도시계획시설 공원(도시자연공원·묘지공원 제외)에
  생활권계획 공원의 강변공원·기타공원(한강공원, 올림픽공원 등)을 더한다. 겹친 곳은 한 번만 센다

경찰관서 파일은 주소만 있어서 도로명주소 주소DB로 법정동을 찾고, 그 법정동의 중심점에 있다고
보고 센다. CCTV는 구마다 표준데이터 등록량이 크게 달라 쓰지 않는다.
결정 이유는 housing README "6. 생활 지표"에 적었다.

실행 예:
    uv run python -m app.domains.housing.batch.build_life_factors
"""

import argparse
import csv
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import shapefile
import shapely
from pyproj import Transformer
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from app.core.logging import setup_logging
from app.domains.housing.batch.build_region_dongs import BOUNDARY_CRS, BOUNDARY_DIR, find_latest

logger = logging.getLogger(__name__)

LIFE_DIR = Path("data/raw/life")
JUSO_FILE = Path("data/raw/juso/rnaddrkor_seoul.txt")
OUT_FILE = Path("data/processed/life_factors.csv")

LATLNG_CRS = "EPSG:4326"
WALK_METERS = 800  # 걸어서 약 10분 (시속 4.8km)
SCORE_DECIMALS = 1

# 원본 파일 이름 패턴. 이름에 기준일이 들어 있어 가장 마지막 파일이 최신이다
CRIME_PATTERN = "경찰청_범죄 발생 지역별 통계_*.csv"
POPULATION_PATTERN = "행정안전부_지역별(법정동) 성별 연령별 주민등록 인구수_*.csv"
STORE_PATTERN = "소상공인시장진흥공단_상가(상권)정보_서울_*.csv"
POLICE_PATTERNS = (
    "경찰청_전국 지구대 파출소 주소 현황_*.csv",
    "경찰청_전국 치안센터 주소 현황_*.csv",
)

# 경찰청 5대 범죄: 범죄 발생 지역별 통계의 (범죄대분류, 범죄중분류)로 고른다
# 강력범죄 중 살인·강도·성폭력(방화 제외) + 절도범죄 + 폭력범죄
FIVE_CRIME_GROUPS = frozenset({"절도범죄", "폭력범죄"})
VIOLENT_GROUP = "강력범죄"
VIOLENT_EXCLUDED = frozenset({"방화"})
CRIME_RATE_PER = 1000  # 주민 1천 명당
SEOUL = "서울특별시"
CRIME_COLUMN_PREFIX = "서울 "  # 범죄 통계의 구 열 이름. 예: "서울 종로구"

# 공원 구역: 서울시 도시계획시설(공간시설) SHP. 받은 폴더 이름에 기준 연월이 들어 있다
# 예: data/raw/life/park_area/533_UQ153_도시계획시설(공간시설)_202609/shp파일/UPIS_C_UQ153.shp
PARK_DIR = LIFE_DIR / "park_area"
PARK_SHP = "*/shp파일/UPIS_C_UQ153.shp"
PARK_CRS = "EPSG:5174"  # Bessel 1841 TM 중부원점
PARK_GROUP = "UQT200"  # 대분류(LCLAS_CL) 공원
# 중분류(MLSFC_CL). 산 전체가 들어가는 도시자연공원(UQT230)과 묘지공원(UQT240)은 뺀다
PARK_KINDS = frozenset(
    {
        "UQT205",  # 소공원
        "UQT210",  # 어린이공원
        "UQT220",  # 근린공원
        "UQT250",  # 체육공원
        "UQT260",  # 역사공원
        "UQT270",  # 문화공원
        "UQT280",  # 수변공원
        "UQT290",  # 공원시설 기타 (가로공원 등 작은 공원)
    }
)
# 보충 공원 구역: 서울시 생활권계획 생활서비스시설_공원 SHP(ZON216, EPSG:5174).
# 도시계획시설 공원에 없는 한강공원(강변공원)과 올림픽공원·용산가족공원(기타공원)을 더한다
ZONE_PARK_SHP = PARK_DIR / "UPIS_SHP_ZON216" / "UPIS_SHP_ZON216.shp"
ZONE_PARK_KINDS = ("강변공원", "기타공원")  # LABEL 앞부분. 예: "강변공원(여의도지구)"

# 안전 점수 가중치: 행정안전부 지역안전지수(2024) 범죄 분야에서 데이터가 있는 지표만 쓴다.
# CCTV(경감 2.71)는 구마다 등록량이 달라, 의식 지표(20)는 데이터가 없어 뺀다
SAFETY_WEIGHTS = {"crime": 50.0, "bar": 10.0, "police": 17.29}

# 주점: 상권업종중분류명. 요리 주점·생맥주 전문·일반 유흥 주점·무도 유흥 주점
BAR_GROUP = "주점"

# 편의시설: 상권업종소분류명
STORE_KINDS = frozenset({"편의점", "슈퍼마켓", "약국", "세탁소"})
CLINIC_GROUP = "의원"  # 상권업종중분류명. 동네 의원
CLINIC_EXCLUDED = frozenset(
    {
        "성형외과 의원",  # 미용 목적이 많고 일부 지역에 몰려 있다
        "피부/비뇨기과 의원",
        "방사선 진단/병리 검사 의원",  # 사람이 직접 찾아가는 곳이 아니다
    }
)

SAFETY, CONVENIENCE, PARK = "SAFETY", "CONVENIENCE", "PARK"
CSV_COLUMNS = [
    "bjd_code",
    "factor_scores",
    "factor_base_date",
    "area_km2",
    "gu_crime_rate",
    "bar_count",
    "police_count",
    "store_count",
    "park_area_m2",
]


@dataclass
class DongFactors:
    """법정동 하나의 800m 영역 안 시설 수, 속한 구의 범죄율, 점수."""

    bjd_code: str
    area_km2: float
    gu_crime_rate: float = 0.0  # 주민 1천 명당 5대 범죄 발생 건수
    bar_count: int = 0
    police_count: int = 0
    store_count: int = 0
    park_area_m2: float = 0.0
    scores: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Point:
    lat: float
    lng: float


# ---------------------------------------------------------------------------
# 원본 읽기
# ---------------------------------------------------------------------------


def read_csv(path: Path, encoding: str) -> Iterator[dict[str, str]]:
    with path.open(encoding=encoding, newline="") as f:
        yield from csv.DictReader(f)


def to_float(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


def gu_populations(rows: Iterable[dict[str, str]]) -> tuple[dict[str, int], dict[str, str]]:
    """서울 법정동 주민등록인구를 구로 합친다.

    반환: (구 코드 5자리 → 인구, 구 이름 → 구 코드). 구 코드는 법정동코드 앞 5자리다.
    """
    populations: Counter[str] = Counter()
    gu_codes: dict[str, str] = {}
    for row in rows:
        if row["시도명"] != SEOUL or not row["읍면동명"] or row["리명"]:
            continue
        gu_code = row["법정동코드"][:5]
        populations[gu_code] += int(row["계"])
        gu_codes[row["시군구명"]] = gu_code
    return dict(populations), gu_codes


def is_five_crime(row: dict[str, str]) -> bool:
    group = row["범죄대분류"]
    if group in FIVE_CRIME_GROUPS:
        return True
    return group == VIOLENT_GROUP and row["범죄중분류"] not in VIOLENT_EXCLUDED


def gu_crime_rates(
    crime_rows: Iterable[dict[str, str]],
    populations: dict[str, int],
    gu_codes: dict[str, str],
) -> dict[str, float]:
    """구 코드 → 주민 1천 명당 5대 범죄 발생 건수.

    범죄 통계는 구 이름으로 되어 있어 인구 파일의 구 코드로 바꾼다.
    """
    counts: Counter[str] = Counter()
    for row in crime_rows:
        if not is_five_crime(row):
            continue
        for column, value in row.items():
            if column.startswith(CRIME_COLUMN_PREFIX):
                gu_code = gu_codes[column.removeprefix(CRIME_COLUMN_PREFIX)]
                counts[gu_code] += int(value or 0)
    return {
        gu_code: counts[gu_code] / population * CRIME_RATE_PER
        for gu_code, population in populations.items()
        if gu_code in counts
    }


def is_daily_store(row: dict[str, str]) -> bool:
    kind = row["상권업종소분류명"]
    if kind in STORE_KINDS:
        return True
    return row["상권업종중분류명"] == CLINIC_GROUP and kind not in CLINIC_EXCLUDED


def is_bar(row: dict[str, str]) -> bool:
    return row["상권업종중분류명"] == BAR_GROUP


def store_points(rows: Iterable[dict[str, str]], keep=is_daily_store) -> list[Point]:
    """keep을 통과한 업소의 위치. 기본은 편의시설, 주점은 keep=is_bar."""
    points = []
    for row in rows:
        if not keep(row):
            continue
        lat, lng = to_float(row["위도"]), to_float(row["경도"])
        if lat is not None and lng is not None:
            points.append(Point(lat, lng))
    return points


# ---------------------------------------------------------------------------
# 경찰관서 주소 → 법정동
# ---------------------------------------------------------------------------

# 도로명 + 건물번호. 예: "퇴계로49길 13", "동호로5길 15", "도봉로169나길 4", "참숯1길 33"
ROAD_PATTERN = re.compile(r"([가-힣0-9]+?(?:로|길)(?:\d+[가-힣]?길)?)(\d+)(?:-(\d+))?(?!\d)")
GU_PATTERN = re.compile(r"([가-힣]+구)\s")
# 괄호 안 참고항목, 쉼표 뒤 관서명, "번지", "1층" 같은 표기
ADDRESS_NOISE = re.compile(r"\(.*?\)|,.*$|번지|\d+층")
ADDRESS_PREFIX = re.compile(r"^\s*(서울(특별)?시?)?\s*([가-힣]+구)?\s*")

# (도로명, 건물본번, 건물부번) → {구 이름: {법정동코드}}
JusoIndex = dict[tuple[str, int, int], dict[str, set[str]]]


def load_juso_index(path: Path) -> JusoIndex:
    """도로명주소 주소DB(서울, CP949, | 구분)에서 도로명·건물번호 → 법정동코드 색인을 만든다.

    사용하는 칸: 1 법정동코드, 3 시군구명, 10 도로명, 12 건물본번, 13 건물부번
    """
    index: JusoIndex = {}
    with path.open(encoding="cp949") as f:
        for line in f:
            cols = line.rstrip("\r\n").split("|")
            key = (cols[10], int(cols[12]), int(cols[13] or 0))
            index.setdefault(key, {}).setdefault(cols[3], set()).add(cols[1])
    return index


def find_bjd_code(address: str, index: JusoIndex) -> str | None:
    """경찰관서 도로명주소에서 법정동코드를 찾는다. 못 찾거나 여러 개면 None."""
    gu = GU_PATTERN.search(address + " ")
    text = ADDRESS_PREFIX.sub("", ADDRESS_NOISE.sub("", address)).replace(" ", "")
    for match in ROAD_PATTERN.finditer(text):
        road, main_no, sub_no = match.group(1), int(match.group(2)), int(match.group(3) or 0)
        by_gu = index.get((road, main_no, sub_no))
        if not by_gu:
            continue
        if gu and gu.group(1) in by_gu:
            by_gu = {gu.group(1): by_gu[gu.group(1)]}
        codes = set().union(*by_gu.values())
        if len(codes) == 1:
            return codes.pop()
    return None


def police_addresses(rows: Iterable[dict[str, str]]) -> list[str]:
    """서울청 소속 지구대·파출소·치안센터 주소."""
    return [row["주소"] for row in rows if row["시도청"] == "서울청"]


def police_counts(addresses: Iterable[str], index: JusoIndex) -> tuple[Counter[str], list[str]]:
    """법정동별 경찰관서 수와 법정동을 못 찾은 주소 목록."""
    counts: Counter[str] = Counter()
    unmatched = []
    for address in addresses:
        code = find_bjd_code(address, index)
        if code:
            counts[code] += 1
        else:
            unmatched.append(address.strip())
    return counts, unmatched


# ---------------------------------------------------------------------------
# 영역 안 세기와 점수
# ---------------------------------------------------------------------------


def load_boundaries(shp_path: Path) -> dict[str, BaseGeometry]:
    """법정동 경계 SHP(EPSG:5186, 미터 단위)에서 법정동코드 → 경계 도형."""
    boundaries = {}
    with shapefile.Reader(str(shp_path), encoding="euc-kr") as reader:
        for shape_record in reader.iterShapeRecords():
            bjd_code = shape_record.record["EMD_CD"] + "00"
            boundaries[bjd_code] = shape(shape_record.shape.__geo_interface__)
    return boundaries


def walk_areas(boundaries: dict[str, BaseGeometry]) -> dict[str, BaseGeometry]:
    """동 경계를 걸어서 10분(800m) 넓힌 영역."""
    return {code: geom.buffer(WALK_METERS) for code, geom in boundaries.items()}


def project(points: list[Point]) -> tuple[list[float], list[float]]:
    """위도·경도를 경계 SHP와 같은 좌표계(미터)로 바꾼다."""
    to_meters = Transformer.from_crs(LATLNG_CRS, BOUNDARY_CRS, always_xy=True)
    xs, ys = to_meters.transform([p.lng for p in points], [p.lat for p in points])
    return list(xs), list(ys)


def count_in_areas(areas: dict[str, BaseGeometry], points: list[Point]) -> dict[str, int]:
    """영역마다 안에 들어온 점의 수."""
    if not points:
        return dict.fromkeys(areas, 0)
    xs, ys = project(points)
    return {code: int(shapely.contains_xy(area, xs, ys).sum()) for code, area in areas.items()}


def latest_park_shp(park_dir: Path) -> Path:
    """기준 연월이 가장 늦은 공원 SHP. 폴더 이름 앞부분이 받을 때마다 달라 연월 숫자로 고른다."""
    files = list(park_dir.glob(PARK_SHP))
    if not files:
        raise FileNotFoundError(f"{park_dir}에 {PARK_SHP} 파일이 없습니다.")
    return max(files, key=lambda path: re.findall(r"\d{6,8}", path.parts[-3])[-1:])


def is_park(record: dict) -> bool:
    return record["LCLAS_CL"] == PARK_GROUP and record["MLSFC_CL"] in PARK_KINDS


def is_zone_park(record: dict) -> bool:
    return record["LABEL"].startswith(ZONE_PARK_KINDS)


def read_park_shapes(shp_path: Path, keep: Callable[[dict], bool]) -> list[BaseGeometry]:
    """공원 SHP(EPSG:5174)에서 keep에 맞는 구역을 경계 SHP와 같은 좌표계(EPSG:5186)로 읽는다."""
    to_boundary = Transformer.from_crs(PARK_CRS, BOUNDARY_CRS, always_xy=True)
    parks = []
    with shapefile.Reader(str(shp_path), encoding="cp949") as reader:
        for shape_record in reader.iterShapeRecords():
            if keep(shape_record.record.as_dict()):
                geom = shape(shape_record.shape.__geo_interface__)
                parks.append(shapely.transform(geom, to_boundary.transform, interleaved=False))
    return parks


def load_parks(shp_path: Path, zone_shp_path: Path) -> list[BaseGeometry]:
    """도시계획시설 공원과 보충 공원(강변·기타공원)을 읽어 겹치는 구역은 하나로 합친다."""
    parks = read_park_shapes(shp_path, is_park) + read_park_shapes(zone_shp_path, is_zone_park)
    merged = shapely.union_all(shapely.make_valid(parks))
    return list(shapely.get_parts(merged))


def park_area_in_areas(
    areas: dict[str, BaseGeometry], parks: list[BaseGeometry]
) -> dict[str, float]:
    """영역마다 그 안에 걸친 공원 면적(㎡). 공원이 영역 밖으로 나간 부분은 세지 않는다."""
    tree = shapely.STRtree(parks)
    totals = {}
    for code, area in areas.items():
        nearby = tree.geometries.take(tree.query(area, predicate="intersects"))
        totals[code] = float(shapely.area(shapely.intersection(nearby, area)).sum())
    return totals


def centroid_counts(
    areas: dict[str, BaseGeometry],
    boundaries: dict[str, BaseGeometry],
    counts: Counter[str],
) -> dict[str, int]:
    """동 단위로만 아는 시설(경찰관서)을 그 동의 중심점에 있다고 보고 영역 안의 수를 센다.

    경계가 영역에 닿는 동을 통째로 세면 작은 동이 많은 곳(문래동1~6가 등)에서 같은 시설을
    여러 동이 나눠 세어 수가 크게 부풀기 때문에 중심점 하나로 센다.
    """
    centers = [(boundaries[code].centroid, n) for code, n in counts.items() if code in boundaries]
    return {
        code: sum(n for center, n in centers if area.contains(center))
        for code, area in areas.items()
    }


def percentile_scores(values: dict[str, float]) -> dict[str, float]:
    """값의 순위를 0~100으로 바꾼다. 가장 작으면 0, 가장 크면 100, 같은 값은 평균 순위."""
    ordered = sorted(values.values())
    n = len(ordered)
    if n == 1:
        return dict.fromkeys(values, 100.0)
    first: dict[float, int] = {}
    last: dict[float, int] = {}
    for i, v in enumerate(ordered):
        first.setdefault(v, i)
        last[v] = i
    return {
        code: round((first[v] + last[v]) / 2 / (n - 1) * 100, SCORE_DECIMALS)
        for code, v in values.items()
    }


def score_dongs(dongs: list[DongFactors]) -> list[DongFactors]:
    """구 범죄율과 시설 밀도(㎢당)를 순위 점수로 바꿔 scores를 채운다."""

    def density(get) -> dict[str, float]:
        return {d.bjd_code: get(d) / d.area_km2 for d in dongs}

    # 범죄율과 주점은 적을수록 안전하므로 부호를 바꿔 순위를 매긴다
    crime = percentile_scores({d.bjd_code: -d.gu_crime_rate for d in dongs})
    bar = percentile_scores(density(lambda d: -d.bar_count))
    police = percentile_scores(density(lambda d: d.police_count))
    safety_parts = {"crime": crime, "bar": bar, "police": police}
    weight_sum = sum(SAFETY_WEIGHTS.values())
    store = percentile_scores(density(lambda d: d.store_count))
    park = percentile_scores(density(lambda d: d.park_area_m2))
    for d in dongs:
        code = d.bjd_code
        d.scores = {
            SAFETY: round(
                sum(w * safety_parts[k][code] for k, w in SAFETY_WEIGHTS.items()) / weight_sum,
                SCORE_DECIMALS,
            ),
            CONVENIENCE: store[code],
            PARK: park[code],
        }
    return dongs


def build_life_factors(
    boundaries: dict[str, BaseGeometry],
    crime_rates: dict[str, float],
    parks: list[BaseGeometry],
    stores: list[Point],
    bars: list[Point],
    police: Counter[str],
) -> list[DongFactors]:
    missing = sorted({code[:5] for code in boundaries} - crime_rates.keys())
    if missing:
        raise ValueError(f"범죄율이 없는 구: {missing}")
    areas = walk_areas(boundaries)
    park_sum = park_area_in_areas(areas, parks)
    store_sum = count_in_areas(areas, stores)
    bar_sum = count_in_areas(areas, bars)
    police_sum = centroid_counts(areas, boundaries, police)
    dongs = [
        DongFactors(
            bjd_code=code,
            area_km2=area.area / 1_000_000,
            gu_crime_rate=crime_rates[code[:5]],
            bar_count=bar_sum[code],
            police_count=police_sum[code],
            store_count=store_sum[code],
            park_area_m2=park_sum[code],
        )
        for code, area in sorted(areas.items())
    ]
    return score_dongs(dongs)


def write_csv(dongs: list[DongFactors], base_date: date, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)
        for d in dongs:
            writer.writerow(
                [
                    d.bjd_code,
                    json.dumps(d.scores),
                    base_date.isoformat(),
                    f"{d.area_km2:.3f}",
                    f"{d.gu_crime_rate:.1f}",
                    d.bar_count,
                    d.police_count,
                    d.store_count,
                    f"{d.park_area_m2:.1f}",
                ]
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="생활 지표 점수(안전·편의시설·공원) CSV 만들기")
    parser.add_argument("--out", type=Path, default=OUT_FILE, help="저장할 CSV 경로")
    args = parser.parse_args()
    setup_logging()

    boundaries = load_boundaries(find_latest(BOUNDARY_DIR, "LSMD_ADM_SECT_UMD_11_*.shp"))
    populations, gu_codes = gu_populations(
        read_csv(find_latest(LIFE_DIR, POPULATION_PATTERN), "cp949")
    )
    crime_rates = gu_crime_rates(
        read_csv(find_latest(LIFE_DIR, CRIME_PATTERN), "cp949"), populations, gu_codes
    )
    parks = load_parks(latest_park_shp(PARK_DIR), ZONE_PARK_SHP)
    store_rows = list(read_csv(find_latest(LIFE_DIR, STORE_PATTERN), "utf-8-sig"))
    stores = store_points(store_rows)
    bars = store_points(store_rows, keep=is_bar)

    addresses = []
    for pattern in POLICE_PATTERNS:
        addresses += police_addresses(read_csv(find_latest(LIFE_DIR, pattern), "cp949"))
    police, unmatched = police_counts(addresses, load_juso_index(JUSO_FILE))
    for address in unmatched:
        logger.warning("경찰관서 법정동 못 찾음: %s", address)

    dongs = build_life_factors(boundaries, crime_rates, parks, stores, bars, police)
    write_csv(dongs, date.today(), args.out)
    logger.info(
        "법정동 %d개 저장: %s (범죄율 %d개 구, 공원 %d, 편의시설 %d, 주점 %d, 경찰관서 %d/%d)",
        len(dongs),
        args.out,
        len(crime_rates),
        len(parks),
        len(stores),
        len(bars),
        len(addresses),
        len(addresses) - len(unmatched),
    )


if __name__ == "__main__":
    main()
