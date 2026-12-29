"""서울 법정동 마스터 만들기. (ai #34, 담당: 혜빈)

원본 파일 3개를 합쳐 region_dongs 테이블에 넣을 행을 CSV로 만든다.

- 법정동코드 전체자료(행정표준코드관리시스템): 서울 법정동 목록, 구 이름, 동 이름
- KIKmix(행정안전부): 법정동 → 행정동 코드·이름 매핑. 생활 지표가 행정동 기준이라 코드가 필요하고,
  직장 위치를 행정동 이름("역삼1동")으로 말해도 찾을 수 있게 이름도 같이 넣는다(ai #41)
- 법정동 경계 SHP(V-World, EPSG:5186): 동 중심 좌표

생활 지표 점수(factor_scores)는 #37에서 채운다.

실행 예:
    uv run python -m app.domains.housing.batch.build_region_dongs
"""

import argparse
import csv
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import shapefile
from openpyxl import load_workbook
from pyproj import Transformer
from shapely.geometry import shape

from app.core.logging import setup_logging

logger = logging.getLogger(__name__)

BJD_FILE = Path("data/raw/bjd_code/법정동코드 전체자료.txt")
ADM_MAPPING_DIR = Path("data/raw/adm_mapping")
BOUNDARY_DIR = Path("data/raw/umd_boundary")
OUT_FILE = Path("data/processed/region_dongs.csv")

SEOUL_PREFIX = "11"
# 경계 SHP 좌표계(Korea 2000 / Central Belt 2010) → 위도·경도(WGS84)
BOUNDARY_CRS = "EPSG:5186"
LATLNG_CRS = "EPSG:4326"
COORD_DECIMALS = 6  # region_dongs.latitude/longitude가 NUMERIC(9,6)

CSV_COLUMNS = [
    "bjd_code",
    "gu_code",
    "gu_name",
    "dong_name",
    "latitude",
    "longitude",
    "adm_codes",
    "adm_names",
]


@dataclass
class RegionDong:
    bjd_code: str
    gu_code: str
    gu_name: str
    dong_name: str
    latitude: float | None = None
    longitude: float | None = None
    adm_codes: list[str] = field(default_factory=list)
    adm_names: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AdmMapping:
    """법정동코드 → 행정동 코드 목록, 법정동코드 → 행정동 이름 목록."""

    codes: dict[str, list[str]]
    names: dict[str, list[str]]


def is_seoul_dong_code(code: str) -> bool:
    """서울의 동 단위 법정동코드인지 본다. (시·구 단위, 리 단위 코드는 제외)"""
    return (
        len(code) == 10
        and code.startswith(SEOUL_PREFIX)
        and code[5:8] != "000"  # 000이면 시·구 단위
        and code.endswith("00")  # 00이 아니면 리 단위
    )


def load_seoul_dongs(path: Path = BJD_FILE) -> list[RegionDong]:
    """법정동코드 파일에서 현재 존재하는 서울 법정동을 읽는다.

    파일은 CP949 인코딩, 탭 구분(법정동코드, 법정동명, 폐지여부)이다.
    법정동명은 "서울특별시 종로구 청운동" 형식이다.
    """
    dongs = []
    with path.open(encoding="cp949") as f:
        next(f)  # 헤더
        for line in f:
            code, name, status = line.rstrip("\r\n").split("\t")
            if status != "존재" or not is_seoul_dong_code(code):
                continue
            _sido, gu_name, dong_name = name.split(" ", maxsplit=2)
            dongs.append(
                RegionDong(bjd_code=code, gu_code=code[:5], gu_name=gu_name, dong_name=dong_name)
            )
    return dongs


def parse_adm_mapping(rows: Iterable[tuple]) -> AdmMapping:
    """KIKmix 행에서 법정동코드 → 행정동 코드·이름 목록을 만든다.

    행 형식: (행정동코드, 시도명, 시군구명, 읍면동명, 법정동코드, 동리명, 생성일자, 말소일자)
    읍면동명이 행정동 이름이다(예: 청운효자동).
    말소된 행과 시·구 단위 행은 뺀다. 한 법정동이 여러 행정동에 걸치면 코드·이름이 여러 개다.
    """
    codes: dict[str, set[str]] = {}
    names: dict[str, set[str]] = {}
    for row in rows:
        adm_code, adm_name, bjd_code, deleted_at = row[0], row[3], row[4], row[7]
        if not adm_code or not bjd_code or deleted_at:
            continue
        adm_code, bjd_code = str(adm_code), str(bjd_code)
        if not is_seoul_dong_code(bjd_code) or not is_seoul_dong_code(adm_code):
            continue
        codes.setdefault(bjd_code, set()).add(adm_code)
        if adm_name:
            names.setdefault(bjd_code, set()).add(str(adm_name).strip())
    return AdmMapping(
        codes={bjd: sorted(v) for bjd, v in codes.items()},
        names={bjd: sorted(v) for bjd, v in names.items()},
    )


def find_latest(directory: Path, pattern: str) -> Path:
    """이름순으로 가장 마지막 파일을 고른다. (파일 이름에 날짜가 들어 있어 최신 파일이 된다)"""
    files = sorted(directory.glob(pattern))
    if not files:
        raise FileNotFoundError(f"{directory}에 {pattern} 파일이 없습니다.")
    return files[-1]


def load_adm_mapping(path: Path) -> AdmMapping:
    """KIKmix 엑셀 파일을 읽어 법정동코드 → 행정동 코드·이름 목록을 만든다."""
    workbook = load_workbook(path, read_only=True)
    try:
        rows = workbook.worksheets[0].iter_rows(min_row=2, values_only=True)
        return parse_adm_mapping(rows)
    finally:
        workbook.close()


def load_centroids(shp_path: Path) -> dict[str, tuple[float, float]]:
    """법정동 경계 SHP에서 법정동코드 → (위도, 경도) 중심 좌표를 만든다.

    EMD_CD(8자리) 뒤에 "00"을 붙이면 법정동코드(10자리)가 된다.
    중심은 경계 도형의 무게중심(centroid)이다.
    """
    to_latlng = Transformer.from_crs(BOUNDARY_CRS, LATLNG_CRS, always_xy=True)
    centroids = {}
    with shapefile.Reader(str(shp_path), encoding="euc-kr") as reader:
        for shape_record in reader.iterShapeRecords():
            bjd_code = shape_record.record["EMD_CD"] + "00"
            center = shape(shape_record.shape.__geo_interface__).centroid
            lng, lat = to_latlng.transform(center.x, center.y)
            centroids[bjd_code] = (round(lat, COORD_DECIMALS), round(lng, COORD_DECIMALS))
    return centroids


def build_region_dongs(
    dongs: list[RegionDong],
    adm_mapping: AdmMapping,
    centroids: dict[str, tuple[float, float]],
) -> list[RegionDong]:
    """법정동 목록에 행정동 매핑과 중심 좌표를 붙인다. 빠진 값은 경고만 남긴다."""
    for dong in dongs:
        dong.adm_codes = adm_mapping.codes.get(dong.bjd_code, [])
        dong.adm_names = adm_mapping.names.get(dong.bjd_code, [])
        if not dong.adm_codes:
            logger.warning("행정동 매핑 없음: %s %s", dong.bjd_code, dong.dong_name)
        if dong.bjd_code in centroids:
            dong.latitude, dong.longitude = centroids[dong.bjd_code]
        else:
            logger.warning("중심 좌표 없음: %s %s", dong.bjd_code, dong.dong_name)
    return dongs


def write_csv(dongs: list[RegionDong], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)
        for d in dongs:
            writer.writerow(
                [
                    d.bjd_code,
                    d.gu_code,
                    d.gu_name,
                    d.dong_name,
                    "" if d.latitude is None else f"{d.latitude:.{COORD_DECIMALS}f}",
                    "" if d.longitude is None else f"{d.longitude:.{COORD_DECIMALS}f}",
                    json.dumps(d.adm_codes),
                    json.dumps(d.adm_names, ensure_ascii=False),
                ]
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="서울 법정동 마스터(region_dongs) CSV 만들기")
    parser.add_argument("--out", type=Path, default=OUT_FILE, help="저장할 CSV 경로")
    args = parser.parse_args()
    setup_logging()

    dongs = load_seoul_dongs(BJD_FILE)
    adm_mapping = load_adm_mapping(find_latest(ADM_MAPPING_DIR, "KIKmix.*.xlsx"))
    centroids = load_centroids(find_latest(BOUNDARY_DIR, "LSMD_ADM_SECT_UMD_11_*.shp"))
    rows = build_region_dongs(dongs, adm_mapping, centroids)
    write_csv(rows, args.out)

    missing_adm = sum(1 for d in rows if not d.adm_codes)
    missing_center = sum(1 for d in rows if d.latitude is None)
    logger.info(
        "법정동 %d개 저장: %s (행정동 매핑 없음 %d, 중심 좌표 없음 %d)",
        len(rows),
        args.out,
        missing_adm,
        missing_center,
    )


if __name__ == "__main__":
    main()
