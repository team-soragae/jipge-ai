"""동별 전월세 시세 집계 테스트. (ai #38)

계산은 DB 없이 확인한다. 저장은 `-m db`로 실제 DB에서 확인하되 트랜잭션을 되돌린다.
"""

from datetime import date

import pytest
from sqlalchemy import func, select

from app.db.session import dispose_engine, get_engine
from app.domains.housing.batch.build_market_stats import (
    Deal,
    active_dongs,
    build_stats,
    is_public_rental,
    quartiles,
    round_half_up,
    save_stats,
    select_deals,
    two_year_period,
)
from app.domains.housing.models import MarketPriceStat, RegionDong

START, END = date(2024, 12, 16), date(2026, 12, 15)
# 합성 데이터. 실제 코드 형식만 맞춘다
DONG_A, DONG_B, GU = "9999010100", "9999010200", "99990"


def _row(**kw: str) -> dict[str, str]:
    row = {
        "bjd_code": DONG_A,
        "gu_code": GU,
        "building_type": "APT",
        "rent_type": "JEONSE",
        "contract_type": "NEW",
        "deposit_manwon": "10000",
        "monthly_rent_manwon": "0",
        "area_band": "A20_40",
        "deal_date": "2026-01-10",
        "building_name": "테스트아파트",
    }
    return row | kw


def _deal(bjd_code: str = DONG_A, deposit: int = 10000, rent: int = 0, **kw: str) -> Deal:
    base = {"building_type": "APT", "area_band": "A20_40", "rent_type": "JEONSE"}
    return Deal(bjd_code=bjd_code, gu_code=GU, deposit=deposit, monthly_rent=rent, **(base | kw))


# ---------------------------------------------------------------- 거래 고르기


@pytest.mark.parametrize(
    "name",
    [
        "래미안하이베르(임대)",
        "가좌행복주택",
        "역세권청년주택",
        "장월에스에이치빌1단지",
        "LH수서2단지",
        "SH대치1단지",
    ],
)
def test_public_rental_names(name: str) -> None:
    assert is_public_rental(name)


@pytest.mark.parametrize("name", ["SHIN YOUNG", "BETHELHOUSE", "청운현대", ""])
def test_not_public_rental_names(name: str) -> None:
    assert not is_public_rental(name)


def test_two_year_period() -> None:
    assert two_year_period(date(2026, 12, 15)) == (START, END)
    assert two_year_period(date(2028, 2, 29)) == (date(2026, 3, 1), date(2028, 2, 29))


def test_select_deals_keeps_new_market_deals_in_period() -> None:
    rows = [
        _row(),
        _row(contract_type="RENEWAL"),
        _row(deal_date="2024-12-15"),  # 기간 하루 전
        _row(building_name="가좌행복주택"),
    ]

    assert [d.deposit for d in select_deals(rows, START, END)] == [10000]


def test_active_dongs_counts_public_rental_deals() -> None:
    rows = [
        _row(bjd_code=DONG_A, building_name="가좌행복주택"),
        _row(bjd_code=DONG_B, contract_type="RENEWAL"),
    ]

    assert active_dongs(rows, START, END) == {DONG_A}


# ---------------------------------------------------------------- 계산


def test_round_half_up() -> None:
    assert round_half_up(2.5) == 3
    assert round_half_up(3.5) == 4
    assert round_half_up(2.4999) == 2


def test_quartiles_even_count_rounds_half_up() -> None:
    # 중앙값 (100 + 101) / 2 = 100.5 → 101. round()였다면 100
    assert quartiles([100, 101]) == (100, 101, 101)
    assert quartiles([1, 2, 3, 4, 5]) == (2, 3, 4)


def test_dong_under_five_uses_gu_row_only() -> None:
    deals = [_deal(DONG_A, 10000 + i) for i in range(5)] + [_deal(DONG_B, 20000)]

    stats = {(s["level"], s["region_code"]): s for s in build_stats(deals, START, END)}

    assert set(stats) == {("DONG", DONG_A), ("GU", GU)}
    assert stats[("DONG", DONG_A)]["sample_count"] == 5
    assert stats[("GU", GU)]["sample_count"] == 6
    assert stats[("DONG", DONG_A)]["period_start"] == START


def test_jeonse_and_monthly_values() -> None:
    jeonse = [_deal(deposit=d) for d in (10000, 12000, 14000, 16000, 18000)]
    monthly = [_deal(deposit=1000, rent=r, rent_type="MONTHLY") for r in (50, 55, 60, 65, 70)]

    stats = {
        s["rent_type"]: s for s in build_stats(jeonse + monthly, START, END) if s["level"] == "DONG"
    }

    assert stats["JEONSE"]["median_deposit_manwon"] == 14000
    assert stats["JEONSE"]["median_rent_manwon"] == 0
    assert stats["JEONSE"]["p25_rent_manwon"] is None
    assert stats["MONTHLY"]["median_rent_manwon"] == 60
    assert (stats["MONTHLY"]["p25_rent_manwon"], stats["MONTHLY"]["p75_rent_manwon"]) == (55, 65)


# ---------------------------------------------------------------- 저장 (DB)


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
async def test_save_stats_replaces_rows_and_marks_active(conn) -> None:
    for code in (DONG_A, DONG_B):
        await conn.execute(
            RegionDong.__table__.insert().values(
                bjd_code=code, gu_code=GU, gu_name="테스트구", dong_name=code
            )
        )
    stats = build_stats([_deal(deposit=10000 + i) for i in range(5)], START, END)

    await save_stats(conn, stats, {DONG_A})
    count = await save_stats(conn, stats, {DONG_A})

    total = await conn.scalar(select(func.count()).select_from(MarketPriceStat))
    active = dict(
        (
            await conn.execute(
                select(RegionDong.bjd_code, RegionDong.is_active).where(
                    RegionDong.bjd_code.in_([DONG_A, DONG_B])
                )
            )
        ).all()
    )
    assert count == total == 2  # DONG 1 + GU 1
    assert active == {DONG_A: True, DONG_B: False}
