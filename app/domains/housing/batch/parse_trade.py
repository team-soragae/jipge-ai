"""국토부 매매 실거래 원본 정리. (ai #36, 담당: 혜빈)

download_trade가 받은 응답 XML(data/raw/trade/)을 읽어 sale_transactions(테이블 정의서 v2.0)
형식의 CSV를 만든다. 위험분석(화영)이 매매 시세를 조회할 때 쓴다.

- 동 코드·금액 변환은 전월세 정리(parse_rent)와 같다
- 시세가 아닌 거래는 뺀다: 계약 해제(cdealType), 직거래(가족 간 거래 등 시세보다 낮은 경우가 많음),
  토지임대부 아파트(땅값이 빠진 가격)
- 면적: 전용면적(excluUseAr). 단독·다가구는 건물째 거래라 연면적(totalFloorAr)을 쓴다
- 지번: 단독·다가구는 원본에서 가려져(예: "2**") 같은 건물을 찾을 수 없으므로 비운다

실행 예:
    uv run python -m app.domains.housing.batch.parse_trade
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
from app.domains.housing.batch.parse_rent import (
    BUILDING_NAME_FIELDS,
    BUILDING_TYPES,
    SkipItem,
    build_dong_index,
    to_int,
)

logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/trade")
OUT_FILE = Path("data/processed/sale_transactions.csv")
DIRECT_DEAL = "직거래"


@dataclass(frozen=True)
class SaleTransaction:
    """sale_transactions 한 행 (id, collected_at은 DB가 채운다)."""

    bjd_code: str
    building_type: str  # APT / ROW_HOUSE / OFFICETEL / DETACHED
    building_name: str | None
    jibun: str | None
    exclusive_area: float  # ㎡, 소수 둘째 자리. 단독·다가구는 연면적
    floor: int | None
    price_manwon: int
    deal_date: date


def parse_item(
    item: ET.Element, building_type: str, dong_index: dict[tuple[str, str], str]
) -> SaleTransaction:
    def text(tag: str) -> str:
        return (item.findtext(tag) or "").strip()

    # 시세가 아닌 거래부터 거른다
    if text("cdealType"):
        raise SkipItem("계약 해제")
    if text("dealingGbn") == DIRECT_DEAL:
        raise SkipItem("직거래")
    if text("landLeaseholdGbn") == "Y":
        raise SkipItem("토지임대부")

    bjd_code = dong_index.get((text("sggCd"), text("umdNm")))
    if bjd_code is None:
        raise SkipItem("법정동 없음")

    try:
        price = to_int(text("dealAmount"))
        deal_date = date(
            to_int(text("dealYear")), to_int(text("dealMonth")), to_int(text("dealDay"))
        )
    except ValueError as e:
        raise SkipItem("금액·날짜 오류") from e
    if price <= 0:
        raise SkipItem("금액·날짜 오류")

    area_tag = "totalFloorAr" if building_type == "DETACHED" else "excluUseAr"
    try:
        area = round(float(text(area_tag)), 2)
    except ValueError as e:
        raise SkipItem("면적 없음") from e
    if area <= 0:
        raise SkipItem("면적 없음")

    jibun = text("jibun")
    floor_text = text("floor")
    name_field = BUILDING_NAME_FIELDS.get(building_type)
    return SaleTransaction(
        bjd_code=bjd_code,
        building_type=building_type,
        building_name=(text(name_field) or None) if name_field else None,
        jibun=None if not jibun or "*" in jibun else jibun,
        exclusive_area=area,
        floor=int(floor_text) if floor_text.lstrip("-").isdigit() else None,
        price_manwon=price,
        deal_date=deal_date,
    )


def parse_all(
    raw_dir: Path, dong_index: dict[tuple[str, str], str]
) -> tuple[list[SaleTransaction], Counter]:
    """모든 유형의 응답 XML을 정리한다. 뺀 거래는 이유별로 센다."""
    rows: list[SaleTransaction] = []
    skipped: Counter = Counter()
    for building_type in BUILDING_TYPES:
        for path in sorted((raw_dir / building_type).glob("*/*.xml")):
            for item in ET.parse(path).getroot().iter("item"):
                try:
                    rows.append(parse_item(item, building_type, dong_index))
                except SkipItem as e:
                    skipped[str(e)] += 1
    return rows, skipped


def write_csv(rows: list[SaleTransaction], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([fld.name for fld in fields(SaleTransaction)])
        for row in rows:
            writer.writerow("" if value is None else value for value in astuple(row))


def main() -> None:
    parser = argparse.ArgumentParser(description="국토부 매매 실거래 원본 정리")
    parser.add_argument("--out", type=Path, default=OUT_FILE, help="저장할 CSV 경로")
    args = parser.parse_args()
    setup_logging()

    rows, skipped = parse_all(RAW_DIR, build_dong_index())
    write_csv(rows, args.out)
    logger.info("거래 %d건 저장: %s", len(rows), args.out)
    for reason, count in skipped.most_common():
        logger.info("제외 - %s: %d건", reason, count)


if __name__ == "__main__":
    main()
