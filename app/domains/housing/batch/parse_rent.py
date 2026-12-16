"""국토부 전월세 실거래 원본 정리. (ai #35, 담당: 혜빈)

download_rent가 받은 응답 XML(data/raw/rent/)을 읽어 시세 집계(#38)에 쓸 거래 목록을 CSV로 만든다.

- 동 코드: 응답에는 동 이름(umdNm)만 있으므로 "구 코드 + 동 이름"으로 법정동코드를 찾는다
- 금액: "20,000" 같은 쉼표 문자열을 만원 단위 정수로 바꾼다. 월세 0이면 전세(JEONSE)
- 면적: 전용면적(excluUseAr) 기준. 단독·다가구는 전용면적이 없어 계약면적(totalFloorAr)을 쓴다
- 계약 구분: 신규·갱신. 빈칸은 종전 보증금이 없어 신규와 같은 모양이므로 신규(NEW)로 본다

시세에 신규 계약만 쓰는 필터와 최근 2년 기간은 집계 단계(#38)에서 적용한다.

실행 예:
    uv run python -m app.domains.housing.batch.parse_rent
"""

import argparse
import csv
import logging
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import astuple, dataclass, fields
from datetime import date
from pathlib import Path

from app.core.logging import setup_logging
from app.domains.housing.batch.build_region_dongs import BJD_FILE, load_seoul_dongs

logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/rent")
OUT_FILE = Path("data/processed/rent_transactions.csv")
BUILDING_TYPES = ("APT", "ROW_HOUSE", "OFFICETEL", "DETACHED")

# 주택 유형별 건물 이름 필드 (단독·다가구는 없음)
BUILDING_NAME_FIELDS = {"APT": "aptNm", "ROW_HOUSE": "mhouseNm", "OFFICETEL": "offiNm"}

# 면적 구간 (market_price_stats.area_band). 아래 값 이상 ~ 다음 값 미만
AREA_BANDS = ((20, "UNDER_20"), (40, "A20_40"), (60, "A40_60"))
OVER_LAST_BAND = "OVER_60"


@dataclass(frozen=True)
class RentTransaction:
    bjd_code: str
    gu_code: str
    building_type: str  # APT / ROW_HOUSE / OFFICETEL / DETACHED
    rent_type: str  # JEONSE / MONTHLY
    contract_type: str  # NEW / RENEWAL
    deposit_manwon: int
    monthly_rent_manwon: int
    area_m2: float
    area_basis: str  # EXCLUSIVE(전용면적) / CONTRACT(계약면적, 단독·다가구)
    area_band: str
    deal_date: date
    building_name: str
    floor: int | None


class SkipItem(Exception):
    """정리할 수 없는 거래. 메시지는 건너뛴 이유이며 개수를 세는 데 쓴다."""


def to_int(text: str | None) -> int:
    """ "20,000" → 20000. 비어 있거나 숫자가 아니면 ValueError."""
    return int((text or "").replace(",", "").strip())


def area_band(area_m2: float) -> str:
    for upper, band in AREA_BANDS:
        if area_m2 < upper:
            return band
    return OVER_LAST_BAND


def contract_type(text: str | None) -> str:
    """신규·빈칸 → NEW, 갱신 → RENEWAL."""
    return "RENEWAL" if (text or "").strip() == "갱신" else "NEW"


def build_dong_index(path: Path = BJD_FILE) -> dict[tuple[str, str], str]:
    """(구 코드, 동 이름) → 법정동코드. 서울 안에서는 이 조합이 하나로 정해진다."""
    return {(d.gu_code, d.dong_name): d.bjd_code for d in load_seoul_dongs(path)}


def parse_item(
    item: ET.Element, building_type: str, dong_index: dict[tuple[str, str], str]
) -> RentTransaction:
    def text(tag: str) -> str:
        return (item.findtext(tag) or "").strip()

    gu_code, dong_name = text("sggCd"), text("umdNm")
    bjd_code = dong_index.get((gu_code, dong_name))
    if bjd_code is None:
        raise SkipItem("법정동 없음")

    try:
        deposit = to_int(text("deposit"))
        monthly_rent = to_int(text("monthlyRent"))
        deal_date = date(
            to_int(text("dealYear")), to_int(text("dealMonth")), to_int(text("dealDay"))
        )
    except ValueError as e:
        raise SkipItem("금액·날짜 오류") from e

    area_tag, area_basis = (
        ("totalFloorAr", "CONTRACT") if building_type == "DETACHED" else ("excluUseAr", "EXCLUSIVE")
    )
    try:
        area = float(text(area_tag))
    except ValueError as e:
        raise SkipItem("면적 없음") from e
    if area <= 0:
        raise SkipItem("면적 없음")

    floor_text = text("floor")
    name_field = BUILDING_NAME_FIELDS.get(building_type)
    return RentTransaction(
        bjd_code=bjd_code,
        gu_code=gu_code,
        building_type=building_type,
        rent_type="MONTHLY" if monthly_rent > 0 else "JEONSE",
        contract_type=contract_type(text("contractType")),
        deposit_manwon=deposit,
        monthly_rent_manwon=monthly_rent,
        area_m2=area,
        area_basis=area_basis,
        area_band=area_band(area),
        deal_date=deal_date,
        building_name=text(name_field) if name_field else "",
        floor=int(floor_text) if floor_text.lstrip("-").isdigit() else None,
    )


def parse_file(
    path: Path,
    building_type: str,
    dong_index: dict[tuple[str, str], str],
    skipped: Counter,
) -> list[RentTransaction]:
    """응답 XML 파일 하나를 정리한다. 건너뛴 거래는 이유별로 skipped에 센다."""
    rows = []
    for item in ET.parse(path).getroot().iter("item"):
        try:
            rows.append(parse_item(item, building_type, dong_index))
        except SkipItem as e:
            skipped[str(e)] += 1
    return rows


def parse_all(
    raw_dir: Path, dong_index: dict[tuple[str, str], str]
) -> tuple[list[RentTransaction], Counter]:
    rows: list[RentTransaction] = []
    skipped: Counter = Counter()
    for building_type in BUILDING_TYPES:
        for path in sorted((raw_dir / building_type).glob("*/*.xml")):
            rows.extend(parse_file(path, building_type, dong_index, skipped))
    return rows, skipped


def write_csv(rows: list[RentTransaction], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([fld.name for fld in fields(RentTransaction)])
        for row in rows:
            writer.writerow("" if value is None else value for value in astuple(row))


def main() -> None:
    parser = argparse.ArgumentParser(description="국토부 전월세 실거래 원본 정리")
    parser.add_argument("--out", type=Path, default=OUT_FILE, help="저장할 CSV 경로")
    args = parser.parse_args()
    setup_logging()

    rows, skipped = parse_all(RAW_DIR, build_dong_index())
    write_csv(rows, args.out)
    logger.info("거래 %d건 저장: %s", len(rows), args.out)
    for reason, count in skipped.most_common():
        logger.info("건너뜀 - %s: %d건", reason, count)


if __name__ == "__main__":
    main()
