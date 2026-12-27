"""지역추천 초기 데이터 DB 적재. (ai #108, 담당: 혜빈)

data/processed/의 CSV를 #103·#40에서 만든 테이블에 넣는다. 순서는 동 → 매매 → 금리 → 대중교통이다.
매매 거래가 region_dongs를 외래 키로 참조하므로 동이 먼저 들어가야 한다.

데이터셋(data_sync_logs.dataset) → 테이블: 넣는 방식
    REGION_FACTOR → region_dongs: region_dongs.csv에 life_factors.csv(생활 점수)를 붙여
                    동 코드 기준으로 있으면 갱신, 없으면 추가
    SALE_TRADE    → sale_transactions: 전체 삭제 후 다시 넣기
    BASE_RATE     → base_rates: 기준 월 기준으로 있으면 갱신, 없으면 추가
    TRANSIT_NETWORK → transit_lines·transit_stops·transit_links (ai #40):
                    subway_*.csv와 bus_*.csv를 합쳐 세 테이블을 전체 삭제 후 다시 넣기

- region_dongs.is_active는 건드리지 않는다. 거래 0건 동 표시는 시세 배치(#38)가 매일 갱신한다.
- 매매 거래는 행을 구분할 키가 없어서, 한 트랜잭션 안에서 전부 지우고 다시 넣는다.
  중간에 실패하면 지우기도 취소되어 이전 데이터가 그대로 남는다.
- 데이터셋마다 data_sync_logs에 RUNNING으로 먼저 남기고,
  끝나면 SUCCESS/FAILED와 건수·데이터 기준일을 적는다.
  적재가 실패해도 기록은 남도록 기록과 적재를 다른 트랜잭션으로 나눈다.
- 한 데이터셋이 실패하면 뒤 데이터셋은 넣지 않는다. 동이 없으면 매매가 외래 키에 걸리기 때문이다.
- TRANSIT_NETWORK를 넣으면 옛 노선 지도로 계산한 통근 캐시(Valkey `commute:*`)를 지운다.
  지우지 못하면 실패로 끝내서, 다시 실행하거나 손으로 지우게 한다.

실행 예 (jipge-infra DB가 켜져 있고 `uv run alembic upgrade head`가 끝난 상태):
    uv run python -m app.domains.housing.batch.load_tables
    uv run python -m app.domains.housing.batch.load_tables --datasets TRANSIT_NETWORK
"""

import argparse
import asyncio
import csv
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import delete, func, insert, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.clients.valkey import close_valkey, get_valkey
from app.core.logging import setup_logging
from app.db.session import dispose_engine, get_engine
from app.domains.housing.commute import clear_commute_cache
from app.domains.housing.models import (
    BaseRate,
    DataSyncLog,
    RegionDong,
    SaleTransaction,
    SyncStatus,
    TransitLine,
    TransitLink,
    TransitStop,
    TriggerType,
)

logger = logging.getLogger(__name__)

DATA_DIR = Path("data/processed")
CHUNK_SIZE = 5000  # 한 번에 넣는 행 수. 22만 건을 나눠 넣어 메모리와 쿼리 크기를 줄인다
MESSAGE_MAX = 500  # data_sync_logs.message 길이

Row = dict[str, Any]


@dataclass(frozen=True)
class LoadResult:
    """데이터셋 하나를 넣은 결과."""

    row_count: int
    data_base_date: date | None


# ---------------------------------------------------------------- CSV 읽기


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _or_none(value: str) -> str | None:
    """CSV 빈칸은 NULL로 넣는다."""
    return value or None


def read_region_dongs(dongs_path: Path, factors_path: Path) -> list[Row]:
    """동 목록에 생활 점수를 붙인다. 생활 점수가 없는 동이 있으면 멈춘다."""
    factors = {r["bjd_code"]: r for r in _read_csv(factors_path)}
    dong_rows = _read_csv(dongs_path)
    # adm_names는 #41에서 추가한 칸이다. 예전 CSV면 빈 목록으로 넣지 않고 멈춰서 다시 만들게 한다
    if dong_rows and "adm_names" not in dong_rows[0]:
        raise ValueError(
            "region_dongs.csv에 adm_names 칸이 없습니다. build_region_dongs를 다시 실행하세요."
        )
    rows = []
    for r in dong_rows:
        factor = factors.get(r["bjd_code"])
        if factor is None:
            raise ValueError(f"생활 점수가 없는 동이 있습니다: {r['bjd_code']}")
        rows.append(
            {
                "bjd_code": r["bjd_code"],
                "gu_code": r["gu_code"],
                "gu_name": r["gu_name"],
                "dong_name": r["dong_name"],
                "latitude": Decimal(r["latitude"]) if r["latitude"] else None,
                "longitude": Decimal(r["longitude"]) if r["longitude"] else None,
                "adm_codes": json.loads(r["adm_codes"]),
                "adm_names": json.loads(r["adm_names"]),
                "factor_scores": json.loads(factor["factor_scores"]),
                "factor_base_date": date.fromisoformat(factor["factor_base_date"]),
            }
        )
    return rows


def read_sale_transactions(path: Path) -> list[Row]:
    return [
        {
            "bjd_code": r["bjd_code"],
            "building_type": r["building_type"],
            "building_name": _or_none(r["building_name"]),
            "jibun": _or_none(r["jibun"]),
            "exclusive_area": Decimal(r["exclusive_area"]),
            "floor": int(r["floor"]) if r["floor"] else None,
            "price_manwon": int(r["price_manwon"]),
            "deal_date": date.fromisoformat(r["deal_date"]),
        }
        for r in _read_csv(path)
    ]


def read_base_rates(path: Path) -> list[Row]:
    return [
        {"base_month": r["base_month"], "rate": Decimal(r["rate"]), "source": r["source"]}
        for r in _read_csv(path)
    ]


@dataclass(frozen=True)
class TransitNetwork:
    """대중교통 세 테이블에 넣을 행. 지하철과 버스를 합친 것."""

    lines: list[Row]
    stops: list[Row]
    links: list[Row]

    def __len__(self) -> int:
        return len(self.lines) + len(self.stops) + len(self.links)


TRANSIT_SOURCES = ("subway", "bus")  # data/processed/<source>_lines.csv 등


def read_transit_network(data_dir: Path) -> TransitNetwork:
    """지하철·버스 CSV를 합친다. 한쪽 파일이라도 없으면 멈춘다(반쪽 지도로 바꾸지 않는다)."""
    lines, stops, links = [], [], []
    for source in TRANSIT_SOURCES:
        lines += [
            {
                "line_id": r["line_id"],
                "mode": r["mode"],
                "line_name": r["line_name"],
                "headway_min": Decimal(r["headway_min"]) if r["headway_min"] else None,
            }
            for r in _read_csv(data_dir / f"{source}_lines.csv")
        ]
        stops += [
            {
                "stop_id": r["stop_id"],
                "mode": r["mode"],
                "stop_name": r["stop_name"],
                "latitude": Decimal(r["latitude"]),
                "longitude": Decimal(r["longitude"]),
            }
            for r in _read_csv(data_dir / f"{source}_stops.csv")
        ]
        links += [
            {
                "line_id": r["line_id"],
                "from_stop_id": r["from_stop_id"],
                "to_stop_id": r["to_stop_id"],
                "minutes": Decimal(r["minutes"]),
                "distance_m": int(r["distance_m"]) if r["distance_m"] else None,
                "is_estimated": r["is_estimated"] == "true",
            }
            for r in _read_csv(data_dir / f"{source}_links.csv")
        ]
    return TransitNetwork(lines, stops, links)


# ---------------------------------------------------------------- 데이터 기준일


def region_base_date(rows: Sequence[Row]) -> date | None:
    """생활 점수 기준일. 동마다 같지만 다르면 가장 늦은 날."""
    return max((r["factor_base_date"] for r in rows), default=None)


def sale_base_date(rows: Sequence[Row]) -> date | None:
    """가장 최근 거래일."""
    return max((r["deal_date"] for r in rows), default=None)


def rate_base_date(rows: Sequence[Row]) -> date | None:
    """가장 최근 기준 월의 1일. 예: 2026-10 → 2026-10-01"""
    latest = max((r["base_month"] for r in rows), default=None)
    return date.fromisoformat(f"{latest}-01") if latest else None


def transit_base_date(_network: TransitNetwork) -> date | None:
    """원천마다 기준일이 달라(지하철 파일 2024-08-10, 버스 API 받은 달) 비워 둔다."""
    return None


# ---------------------------------------------------------------- 테이블에 넣기
# 커밋은 하지 않는다. 트랜잭션은 부르는 쪽(run_dataset)이 연다.


async def upsert_region_dongs(conn: AsyncConnection, rows: Sequence[Row]) -> int:
    stmt = pg_insert(RegionDong)
    # is_active는 시세 배치(#38) 몫이라 갱신 목록에서 뺀다
    columns = [c for c in rows[0] if c != "bjd_code"] if rows else []
    stmt = stmt.on_conflict_do_update(
        index_elements=[RegionDong.bjd_code],
        set_={c: stmt.excluded[c] for c in columns},
    )
    for i in range(0, len(rows), CHUNK_SIZE):
        await conn.execute(stmt, list(rows[i : i + CHUNK_SIZE]))
    return len(rows)


async def replace_sale_transactions(conn: AsyncConnection, rows: Sequence[Row]) -> int:
    await conn.execute(delete(SaleTransaction))
    for i in range(0, len(rows), CHUNK_SIZE):
        await conn.execute(insert(SaleTransaction), list(rows[i : i + CHUNK_SIZE]))
    return len(rows)


async def upsert_base_rates(conn: AsyncConnection, rows: Sequence[Row]) -> int:
    stmt = pg_insert(BaseRate)
    stmt = stmt.on_conflict_do_update(
        index_elements=[BaseRate.base_month],
        set_={
            "rate": stmt.excluded.rate,
            "source": stmt.excluded.source,
            "collected_at": func.now(),
        },
    )
    if rows:
        await conn.execute(stmt, list(rows))
    return len(rows)


async def replace_transit_network(conn: AsyncConnection, network: TransitNetwork) -> int:
    """세 테이블을 모두 지우고 다시 넣는다.

    외래 키 때문에 지울 때는 구간부터, 넣을 때는 노선부터 한다.
    """
    for model in (TransitLink, TransitStop, TransitLine):
        await conn.execute(delete(model))
    for model, rows in (
        (TransitLine, network.lines),
        (TransitStop, network.stops),
        (TransitLink, network.links),
    ):
        for i in range(0, len(rows), CHUNK_SIZE):
            await conn.execute(insert(model), rows[i : i + CHUNK_SIZE])
    return len(network)


# ---------------------------------------------------------------- 실행과 기록

# 읽은 값은 대부분 행 목록이고, 대중교통만 TransitNetwork다
Loader = Callable[[AsyncConnection, Any], Awaitable[int]]


@dataclass(frozen=True)
class Dataset:
    name: str  # data_sync_logs.dataset
    read: Callable[[Path], Any]
    load: Loader
    base_date: Callable[[Any], date | None]


DATASETS = (
    Dataset(
        "REGION_FACTOR",
        lambda d: read_region_dongs(d / "region_dongs.csv", d / "life_factors.csv"),
        upsert_region_dongs,
        region_base_date,
    ),
    Dataset(
        "SALE_TRADE",
        lambda d: read_sale_transactions(d / "sale_transactions.csv"),
        replace_sale_transactions,
        sale_base_date,
    ),
    Dataset(
        "BASE_RATE",
        lambda d: read_base_rates(d / "base_rates.csv"),
        upsert_base_rates,
        rate_base_date,
    ),
    Dataset("TRANSIT_NETWORK", read_transit_network, replace_transit_network, transit_base_date),
)
DATASET_NAMES = tuple(d.name for d in DATASETS)


async def _start_log(engine: AsyncEngine, dataset: str) -> int:
    async with engine.begin() as conn:
        return await conn.scalar(
            insert(DataSyncLog)
            .values(dataset=dataset, trigger_type=TriggerType.MANUAL, status=SyncStatus.RUNNING)
            .returning(DataSyncLog.id)
        )


async def _finish_log(engine: AsyncEngine, log_id: int, **values: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            update(DataSyncLog)
            .where(DataSyncLog.id == log_id)
            .values(finished_at=func.now(), **values)
        )


async def run_dataset(engine: AsyncEngine, dataset: Dataset, data_dir: Path) -> bool:
    """데이터셋 하나를 넣고 data_sync_logs에 결과를 남긴다. 성공하면 True."""
    log_id = await _start_log(engine, dataset.name)
    try:
        rows = dataset.read(data_dir)
        async with engine.begin() as conn:
            count = await dataset.load(conn, rows)
    except Exception as e:  # 실패 사유를 기록으로 남기고 다음 판단은 부르는 쪽에 맡긴다
        logger.exception("%s 적재 실패", dataset.name)
        message = f"{type(e).__name__}: {e}"[:MESSAGE_MAX]
        await _finish_log(engine, log_id, status=SyncStatus.FAILED, message=message)
        return False

    result = LoadResult(count, dataset.base_date(rows))
    await _finish_log(
        engine,
        log_id,
        status=SyncStatus.SUCCESS,
        row_count=result.row_count,
        data_base_date=result.data_base_date,
    )
    logger.info("%s %d건 적재 (기준일 %s)", dataset.name, result.row_count, result.data_base_date)
    return True


async def load_all(
    engine: AsyncEngine, data_dir: Path = DATA_DIR, names: Sequence[str] = DATASET_NAMES
) -> bool:
    """동 → 매매 → 금리 → 대중교통 순으로 names에 든 것만 넣는다.

    하나라도 실패하면 거기서 멈추고 False.
    """
    for dataset in DATASETS:
        if dataset.name not in names:
            continue
        if not await run_dataset(engine, dataset, data_dir):
            return False
        if dataset.name == "TRANSIT_NETWORK" and not await _clear_commute_cache():
            return False
    return True


async def _clear_commute_cache() -> bool:
    try:
        count = await clear_commute_cache(get_valkey())
    except RedisError as e:
        logger.error(
            "통근 캐시를 지우지 못했습니다(%s). "
            "Valkey를 켜고 다시 실행하거나 commute:* 키를 지우세요.",
            type(e).__name__,
        )
        return False
    logger.info("통근 캐시 %d개 삭제", count)
    return True


async def _main(data_dir: Path, names: Sequence[str]) -> int:
    try:
        ok = await load_all(get_engine(), data_dir, names)
    finally:
        await dispose_engine()
        await close_valkey()
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="지역추천 초기 데이터 DB 적재")
    parser.add_argument(
        "--data-dir", type=Path, default=DATA_DIR, help=f"CSV 폴더 (기본 {DATA_DIR})"
    )
    parser.add_argument(
        "--datasets",
        nargs="+",
        choices=DATASET_NAMES,
        default=list(DATASET_NAMES),
        help="넣을 데이터셋 (기본: 전부)",
    )
    args = parser.parse_args(argv)
    setup_logging()
    return asyncio.run(_main(args.data_dir, args.datasets))


if __name__ == "__main__":
    raise SystemExit(main())
