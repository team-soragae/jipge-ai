"""지역추천 초기 데이터 적재 테스트. (ai #108, 대중교통은 ai #40)

CSV 읽기·기준일은 DB 없이 확인한다.
테이블에 넣는 함수는 `-m db`로 실제 DB에서 확인하되, 트랜잭션을 되돌려 로컬 데이터를 바꾸지 않는다.
"""

import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, update

from app.db.session import dispose_engine, get_engine
from app.domains.housing.batch import load_tables
from app.domains.housing.batch.load_tables import (
    rate_base_date,
    read_base_rates,
    read_region_dongs,
    read_sale_transactions,
    read_transit_network,
    region_base_date,
    replace_sale_transactions,
    replace_transit_network,
    sale_base_date,
    upsert_base_rates,
    upsert_region_dongs,
)
from app.domains.housing.models import (
    BaseRate,
    RegionDong,
    SaleTransaction,
    TransitLine,
    TransitLink,
    TransitStop,
)

# 합성 데이터. 실제 동 코드 형식만 맞춘다
DONG = "9999010100"


def _write(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    return path


@pytest.fixture
def dong_files(tmp_path: Path) -> tuple[Path, Path]:
    dongs = _write(
        tmp_path / "region_dongs.csv",
        [
            "bjd_code",
            "gu_code",
            "gu_name",
            "dong_name",
            "latitude",
            "longitude",
            "adm_codes",
            "adm_names",
        ],
        [
            [
                DONG,
                "99990",
                "테스트구",
                "테스트동",
                "37.500000",
                "127.000000",
                '["9999051500"]',
                '["테스트1동"]',
            ]
        ],
    )
    factors = _write(
        tmp_path / "life_factors.csv",
        ["bjd_code", "factor_scores", "factor_base_date", "area_km2"],
        [[DONG, '{"SAFETY": 41.2, "CONVENIENCE": 2.6, "PARK": 81.5}', "2026-12-22", "1.0"]],
    )
    return dongs, factors


@pytest.fixture
def sale_file(tmp_path: Path) -> Path:
    header = ["bjd_code", "building_type", "building_name", "jibun"]
    header += ["exclusive_area", "floor", "price_manwon", "deal_date"]
    return _write(
        tmp_path / "sale_transactions.csv",
        header,
        [
            [DONG, "APT", "테스트아파트", "12-3", "59.99", "12", "103000", "2026-12-16"],
            [DONG, "DETACHED", "", "", "120.50", "", "85000", "2025-03-02"],
        ],
    )


@pytest.fixture
def rate_file(tmp_path: Path) -> Path:
    return _write(
        tmp_path / "base_rates.csv",
        ["base_month", "rate", "source"],
        [["2026-09", "3.40", "테스트"], ["2026-10", "3.56", "테스트"]],
    )


@pytest.fixture
def transit_dir(tmp_path: Path) -> Path:
    """지하철 노선 1개(역 2개, 양방향)와 버스 노선 1개(정류소 2개, 한 방향)."""
    line_header = ["line_id", "mode", "line_name", "headway_min"]
    stop_header = ["stop_id", "mode", "stop_name", "latitude", "longitude"]
    link_header = ["line_id", "from_stop_id", "to_stop_id", "minutes", "distance_m"]
    link_header += ["is_estimated"]
    _write(tmp_path / "subway_lines.csv", line_header, [["SUBWAY:2호선", "SUBWAY", "2호선", ""]])
    _write(
        tmp_path / "subway_stops.csv",
        stop_header,
        [
            ["SUBWAY:0201", "SUBWAY", "테스트역1", "37.500000", "127.000000"],
            ["SUBWAY:0202", "SUBWAY", "테스트역2", "37.510000", "127.000000"],
        ],
    )
    _write(
        tmp_path / "subway_links.csv",
        link_header,
        [
            ["SUBWAY:2호선", "SUBWAY:0201", "SUBWAY:0202", "1.50", "1100", "false"],
            ["SUBWAY:2호선", "SUBWAY:0202", "SUBWAY:0201", "1.50", "1100", "false"],
        ],
    )
    _write(tmp_path / "bus_lines.csv", line_header, [["BUS:1", "BUS", "100", "6.0"]])
    _write(
        tmp_path / "bus_stops.csv",
        stop_header,
        [
            ["BUS:A", "BUS", "테스트정류소1", "37.500000", "127.010000"],
            ["BUS:B", "BUS", "테스트정류소2", "37.510000", "127.010000"],
        ],
    )
    _write(
        tmp_path / "bus_links.csv",
        link_header,
        [["BUS:1", "BUS:A", "BUS:B", "3.25", "", "true"]],
    )
    return tmp_path


# ---------------------------------------------------------------- CSV 읽기


def test_region_dongs_join_life_factors(dong_files: tuple[Path, Path]) -> None:
    [row] = read_region_dongs(*dong_files)

    assert row["latitude"] == Decimal("37.500000")
    assert row["adm_codes"] == ["9999051500"]
    assert row["adm_names"] == ["테스트1동"]
    assert row["factor_scores"] == {"SAFETY": 41.2, "CONVENIENCE": 2.6, "PARK": 81.5}
    assert row["factor_base_date"] == date(2026, 12, 22)
    assert "is_active" not in row  # 시세 배치(#38) 몫
    assert "area_km2" not in row  # 생활 점수 계산용 값은 저장하지 않는다


def test_region_dongs_without_life_factor_stops(
    tmp_path: Path, dong_files: tuple[Path, Path]
) -> None:
    dongs, _ = dong_files
    empty = _write(tmp_path / "empty.csv", ["bjd_code", "factor_scores", "factor_base_date"], [])

    with pytest.raises(ValueError, match=DONG):
        read_region_dongs(dongs, empty)


def test_region_dongs_old_csv_without_adm_names_stops(tmp_path: Path) -> None:
    # #41 이전에 만든 CSV(adm_names 칸 없음)면 빈 값으로 넣지 않고 다시 만들라고 멈춘다
    old = _write(
        tmp_path / "old.csv",
        ["bjd_code", "gu_code", "gu_name", "dong_name", "latitude", "longitude", "adm_codes"],
        [[DONG, "99990", "테스트구", "테스트동", "37.500000", "127.000000", "[]"]],
    )
    factors = _write(tmp_path / "f.csv", ["bjd_code", "factor_scores", "factor_base_date"], [])

    with pytest.raises(ValueError, match="adm_names"):
        read_region_dongs(old, factors)


def test_sale_blank_values_become_null(sale_file: Path) -> None:
    apt, detached = read_sale_transactions(sale_file)

    assert apt["floor"] == 12
    assert apt["exclusive_area"] == Decimal("59.99")
    assert detached["building_name"] is None
    assert detached["jibun"] is None
    assert detached["floor"] is None


def test_base_dates(dong_files: tuple[Path, Path], sale_file: Path, rate_file: Path) -> None:
    assert region_base_date(read_region_dongs(*dong_files)) == date(2026, 12, 22)
    assert sale_base_date(read_sale_transactions(sale_file)) == date(2026, 12, 16)
    assert rate_base_date(read_base_rates(rate_file)) == date(2026, 10, 1)
    assert sale_base_date([]) is None
    assert rate_base_date([]) is None


def test_transit_network_combines_subway_and_bus(transit_dir: Path) -> None:
    network = read_transit_network(transit_dir)

    assert [r["line_id"] for r in network.lines] == ["SUBWAY:2호선", "BUS:1"]
    assert network.lines[0]["headway_min"] is None
    assert network.lines[1]["headway_min"] == Decimal("6.0")
    assert network.links[2] == {
        "line_id": "BUS:1",
        "from_stop_id": "BUS:A",
        "to_stop_id": "BUS:B",
        "minutes": Decimal("3.25"),
        "distance_m": None,
        "is_estimated": True,
    }
    assert len(network) == 2 + 4 + 3


def test_transit_network_needs_both_sources(transit_dir: Path) -> None:
    (transit_dir / "bus_links.csv").unlink()

    with pytest.raises(FileNotFoundError):
        read_transit_network(transit_dir)


class _CacheStub:
    """load_all이 통근 캐시를 지우는지만 본다."""

    def __init__(self, fail: bool = False) -> None:
        self.cleared = 0
        self.fail = fail


@pytest.fixture
def cache(monkeypatch) -> _CacheStub:
    stub = _CacheStub()

    async def fake_run_dataset(_engine, _dataset, _data_dir) -> bool:
        return True

    async def fake_clear(_valkey) -> int:
        if stub.fail:
            raise RedisConnectionError("down")
        stub.cleared += 1
        return 3

    monkeypatch.setattr(load_tables, "run_dataset", fake_run_dataset)
    monkeypatch.setattr(load_tables, "clear_commute_cache", fake_clear)
    monkeypatch.setattr(load_tables, "get_valkey", lambda: None)
    return stub


@pytest.mark.anyio
async def test_load_all_clears_commute_cache_after_transit(cache: _CacheStub) -> None:
    assert await load_tables.load_all(None, Path("."), ["BASE_RATE"]) is True
    assert cache.cleared == 0

    assert await load_tables.load_all(None, Path("."), ["TRANSIT_NETWORK"]) is True
    assert cache.cleared == 1


@pytest.mark.anyio
async def test_load_all_fails_when_cache_cannot_be_cleared(cache: _CacheStub) -> None:
    cache.fail = True

    assert await load_tables.load_all(None, Path("."), ["TRANSIT_NETWORK"]) is False


# ---------------------------------------------------------------- 테이블에 넣기 (DB)


@pytest.fixture
async def conn():
    """실제 DB에 넣어 보고 끝나면 되돌린다."""
    engine = get_engine()
    async with engine.connect() as connection:
        trans = await connection.begin()
        try:
            yield connection
        finally:
            await trans.rollback()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_upsert_region_dongs_keeps_is_active(conn, dong_files: tuple[Path, Path]) -> None:
    rows = read_region_dongs(*dong_files)
    await upsert_region_dongs(conn, rows)
    await conn.execute(
        update(RegionDong).where(RegionDong.bjd_code == DONG).values(is_active=False)
    )

    rows[0]["dong_name"] = "바뀐동"
    await upsert_region_dongs(conn, rows)

    dong = (await conn.execute(select(RegionDong).where(RegionDong.bjd_code == DONG))).one()
    assert dong.dong_name == "바뀐동"
    assert dong.is_active is False


@pytest.mark.db
@pytest.mark.anyio
async def test_replace_sale_transactions_removes_old_rows(
    conn, dong_files: tuple[Path, Path], sale_file: Path
) -> None:
    await upsert_region_dongs(conn, read_region_dongs(*dong_files))
    rows = read_sale_transactions(sale_file)

    await replace_sale_transactions(conn, rows)
    count = await replace_sale_transactions(conn, rows)

    total = await conn.scalar(select(func.count()).select_from(SaleTransaction))
    assert count == total == 2


@pytest.mark.db
@pytest.mark.anyio
async def test_upsert_base_rates_updates_rate(conn, rate_file: Path) -> None:
    rows = read_base_rates(rate_file)
    await upsert_base_rates(conn, rows)

    rows[1]["rate"] = Decimal("3.60")
    await upsert_base_rates(conn, rows)

    rate = await conn.scalar(select(BaseRate.rate).where(BaseRate.base_month == "2026-10"))
    assert rate == Decimal("3.60")


@pytest.mark.db
@pytest.mark.anyio
async def test_replace_transit_network_removes_old_rows(conn, transit_dir: Path) -> None:
    network = read_transit_network(transit_dir)

    await replace_transit_network(conn, network)
    count = await replace_transit_network(conn, network)

    totals = [
        await conn.scalar(select(func.count()).select_from(model))
        for model in (TransitLine, TransitStop, TransitLink)
    ]
    assert count == 9
    assert totals == [2, 4, 3]
