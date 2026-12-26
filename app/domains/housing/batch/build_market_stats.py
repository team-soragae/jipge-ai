"""동별 전월세 시세 집계. (ai #38, 담당: 혜빈)

parse_rent가 만든 전월세 거래(data/processed/rent_transactions.csv)로
법정동 × 주택 유형 × 면적 구간 × 전세·월세 조합의 중앙값을 계산해 market_price_stats에 넣는다.
규칙과 이유는 jipge-docs 지역추천 설계서 v1.0 3절·4.1절에 있다.

- 기간: 데이터의 가장 최근 거래일까지 2년. 같은 데이터면 언제 돌려도 결과가 같다
- 신규 계약만 쓴다. 갱신 계약은 종전 보증금에 묶여 시세보다 낮다
- 공공임대 거래는 뺀다. 소득·자산 조건과 청약을 거쳐야 해서 누구나 계약할 수 있는 시세가 아니다
- 저장하는 행
    DONG: 동 조합 거래가 5건 이상
    GU:   같은 구 조합 거래가 5건 이상. 동 거래가 5건 미만인 조합은 추천할 때 이 행으로 추정한다
  둘 다 없으면 시세 없음이다
- 중앙값과 25·75 백분위는 만원 단위로 반올림(0.5는 올림)한다.
  파이썬 round()는 0.5를 짝수 쪽으로 보내 쓰지 않는다
- 기간 안 신규 거래가 0건인 동은 region_dongs.is_active = false, 나머지는 true로 바꾼다
- 시세는 한 트랜잭션 안에서 전부 지우고 다시 넣는다.
  is_active 갱신도 같은 트랜잭션이라 실패하면 둘 다 그대로다
- data_sync_logs에 RENT_TRADE로 상태·건수(시세 행 수)·데이터 기준일(기간 끝)을 남긴다

실행 예 (region_dongs가 적재된 상태):
    uv run python -m app.domains.housing.batch.build_market_stats
"""

import argparse
import asyncio
import csv
import logging
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.logging import setup_logging
from app.db.session import dispose_engine, get_engine
from app.domains.housing.models import (
    DataSyncLog,
    MarketPriceStat,
    PriceLevel,
    RegionDong,
    RentType,
    SyncStatus,
    TriggerType,
)

logger = logging.getLogger(__name__)

RENT_FILE = Path("data/processed/rent_transactions.csv")
DATASET = "RENT_TRADE"
PERIOD_YEARS = 2
MIN_SAMPLES = 5  # 이보다 적으면 그 단위의 시세로 쓰지 않는다
CHUNK_SIZE = 5000
MESSAGE_MAX = 500

# 공공임대 표시. 단지 이름에 이 글자가 있으면 뺀다 (2026-12 데이터 기준 4,336건, 신규 계약의 0.48%)
PUBLIC_RENTAL_WORDS = ("임대", "행복주택", "청년주택", "장기전세", "에스에이치")
# 영문은 대소문자를 가리지 않고, 앞뒤가 영문이 아닐 때만 찾는다.
# 예: "SH대치1단지"는 걸리고 "SHIN YOUNG"은 안 걸린다
PUBLIC_RENTAL_PATTERN = re.compile(
    "|".join([*map(re.escape, PUBLIC_RENTAL_WORDS), r"(?<![A-Za-z])(?:LH|SH)(?![A-Za-z])"]),
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Deal:
    """시세 계산에 쓰는 거래 하나 (만원)."""

    bjd_code: str
    gu_code: str
    building_type: str
    area_band: str
    rent_type: str
    deposit: int
    monthly_rent: int


# ---------------------------------------------------------------- 거래 고르기


def is_public_rental(building_name: str) -> bool:
    return bool(PUBLIC_RENTAL_PATTERN.search(building_name))


def two_year_period(latest: date) -> tuple[date, date]:
    """가장 최근 거래일까지 2년. 예: 2026-12-15 → (2024-12-16, 2026-12-15)"""
    try:
        start = latest.replace(year=latest.year - PERIOD_YEARS)
    except ValueError:  # 2월 29일
        start = latest.replace(year=latest.year - PERIOD_YEARS, day=28)
    return start + timedelta(days=1), latest


def read_rent_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def select_deals(rows: Iterable[dict[str, str]], start: date, end: date) -> list[Deal]:
    """기간 안의 신규 계약 중 공공임대가 아닌 거래."""
    deals = []
    for r in rows:
        if r["contract_type"] != "NEW":
            continue
        if not start <= date.fromisoformat(r["deal_date"]) <= end:
            continue
        if is_public_rental(r["building_name"]):
            continue
        deals.append(
            Deal(
                bjd_code=r["bjd_code"],
                gu_code=r["gu_code"],
                building_type=r["building_type"],
                area_band=r["area_band"],
                rent_type=r["rent_type"],
                deposit=int(r["deposit_manwon"]),
                monthly_rent=int(r["monthly_rent_manwon"]),
            )
        )
    return deals


def active_dongs(rows: Iterable[dict[str, str]], start: date, end: date) -> set[str]:
    """기간 안에 신규 거래가 1건이라도 있는 동. 공공임대도 거래가 있는 것으로 센다."""
    return {
        r["bjd_code"]
        for r in rows
        if r["contract_type"] == "NEW" and start <= date.fromisoformat(r["deal_date"]) <= end
    }


# ---------------------------------------------------------------- 계산


def round_half_up(value: float | Decimal) -> int:
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def quartiles(values: Sequence[int]) -> tuple[int, int, int]:
    """(25 백분위, 중앙값, 75 백분위), 만원 단위 반올림.

    백분위는 엑셀 PERCENTILE.INC·numpy 기본값과 같은 방식(양 끝 값 포함 선형 보간)이다.
    """
    q1, median, q3 = statistics.quantiles(values, n=4, method="inclusive")
    return round_half_up(q1), round_half_up(median), round_half_up(q3)


def build_stats(deals: Sequence[Deal], start: date, end: date) -> list[dict[str, Any]]:
    """동·구 단위로 묶어 거래가 5건 이상인 조합만 시세 행으로 만든다."""
    groups: dict[tuple[str, str, str, str, str], list[Deal]] = defaultdict(list)
    for d in deals:
        combo = (d.building_type, d.area_band, d.rent_type)
        groups[(PriceLevel.DONG, d.bjd_code, *combo)].append(d)
        groups[(PriceLevel.GU, d.gu_code, *combo)].append(d)

    stats = []
    for (level, region_code, building_type, area_band, rent_type), group in sorted(groups.items()):
        if len(group) < MIN_SAMPLES:
            continue
        dep_p25, dep_median, dep_p75 = quartiles([d.deposit for d in group])
        row = {
            "level": level,
            "region_code": region_code,
            "building_type": building_type,
            "area_band": area_band,
            "rent_type": rent_type,
            "period_start": start,
            "period_end": end,
            "sample_count": len(group),
            "median_deposit_manwon": dep_median,
            "p25_deposit_manwon": dep_p25,
            "p75_deposit_manwon": dep_p75,
            "median_rent_manwon": 0,  # 전세는 월세 0 (테이블 기본값과 같음)
            "p25_rent_manwon": None,
            "p75_rent_manwon": None,
        }
        if rent_type == RentType.MONTHLY:
            rent_p25, rent_median, rent_p75 = quartiles([d.monthly_rent for d in group])
            row |= {
                "median_rent_manwon": rent_median,
                "p25_rent_manwon": rent_p25,
                "p75_rent_manwon": rent_p75,
            }
        stats.append(row)
    return stats


# ---------------------------------------------------------------- 저장


async def save_stats(
    conn: AsyncConnection, stats: Sequence[dict[str, Any]], active: set[str]
) -> int:
    """시세를 전부 바꾸고 is_active를 갱신한다. 커밋은 부르는 쪽이 한다."""
    await conn.execute(delete(MarketPriceStat))
    for i in range(0, len(stats), CHUNK_SIZE):
        await conn.execute(insert(MarketPriceStat), list(stats[i : i + CHUNK_SIZE]))
    await conn.execute(update(RegionDong).values(is_active=RegionDong.bjd_code.in_(active)))
    return len(stats)


async def _start_log(engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        return await conn.scalar(
            insert(DataSyncLog)
            .values(dataset=DATASET, trigger_type=TriggerType.MANUAL, status=SyncStatus.RUNNING)
            .returning(DataSyncLog.id)
        )


async def _finish_log(engine: AsyncEngine, log_id: int, **values: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            update(DataSyncLog)
            .where(DataSyncLog.id == log_id)
            .values(finished_at=func.now(), **values)
        )


async def run(engine: AsyncEngine, rent_file: Path = RENT_FILE) -> bool:
    """시세를 계산해 넣고 data_sync_logs에 결과를 남긴다. 성공하면 True."""
    log_id = await _start_log(engine)
    try:
        rows = read_rent_rows(rent_file)
        latest = max(date.fromisoformat(r["deal_date"]) for r in rows)
        start, end = two_year_period(latest)
        deals = select_deals(rows, start, end)
        active = active_dongs(rows, start, end)
        stats = build_stats(deals, start, end)
        async with engine.begin() as conn:
            count = await save_stats(conn, stats, active)
    except Exception as e:  # 실패 사유를 기록으로 남긴다
        logger.exception("시세 집계 실패")
        message = f"{type(e).__name__}: {e}"[:MESSAGE_MAX]
        await _finish_log(engine, log_id, status=SyncStatus.FAILED, message=message)
        return False

    await _finish_log(
        engine, log_id, status=SyncStatus.SUCCESS, row_count=count, data_base_date=end
    )
    levels = defaultdict(int)
    for s in stats:
        levels[s["level"]] += 1
    logger.info(
        "시세 %d행 저장 (동 %d, 구 %d), 기간 %s~%s, 거래 %d건, 거래 있는 동 %d개",
        count,
        levels[PriceLevel.DONG],
        levels[PriceLevel.GU],
        start,
        end,
        len(deals),
        len(active),
    )
    return True


async def _main(rent_file: Path) -> int:
    try:
        ok = await run(get_engine(), rent_file)
    finally:
        await dispose_engine()
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="동별 전월세 시세 집계")
    parser.add_argument(
        "--rent-file", type=Path, default=RENT_FILE, help=f"전월세 거래 CSV (기본 {RENT_FILE})"
    )
    args = parser.parse_args(argv)
    setup_logging()
    return asyncio.run(_main(args.rent_file))


if __name__ == "__main__":
    raise SystemExit(main())
