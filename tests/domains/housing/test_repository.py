"""추천 데이터 읽기 테스트. (ai #41)

동·구 시세 합치기와 Candidate 만들기는 DB 없이 확인한다.
DB 읽기는 `-m db`로 실제 DB에 합성 데이터를 넣어 확인하고 트랜잭션을 되돌린다.
"""

from datetime import date
from decimal import Decimal

import pytest

from app.db.session import dispose_engine, get_engine
from app.domains.housing.models import (
    AreaBand,
    BaseRate,
    BuildingType,
    MarketPriceStat,
    PriceLevel,
    RegionDong,
    RentType,
)
from app.domains.housing.ranking import PriceRow
from app.domains.housing.repository import (
    DongInfo,
    build_candidates,
    load_latest_rate,
    load_recommend_inputs,
    merge_dong_and_gu,
)

APT, OFFICETEL = BuildingType.APT, BuildingType.OFFICETEL
U20, A20_40 = AreaBand.UNDER_20, AreaBand.A20_40
JEONSE, MONTHLY = RentType.JEONSE, RentType.MONTHLY
DONG, GU = PriceLevel.DONG, PriceLevel.GU

# 합성 데이터. 실제 코드 형식만 맞춘다
DONG_A, DONG_B, DONG_OFF, GU_CODE = "9999010100", "9999010200", "9999010300", "99990"


def row(building, area, rent_type, level, deposit, count=10):
    return PriceRow(building, area, rent_type, level, count, deposit)


# ---------- 동 시세 + 구 시세 합치기 ----------


def test_dong_price_wins_and_gu_fills_missing_combos():
    dong_rows = [row(OFFICETEL, A20_40, JEONSE, DONG, 20_000)]
    gu_rows = [
        row(OFFICETEL, A20_40, JEONSE, GU, 25_000),  # 동 행이 있어서 쓰지 않는다
        row(APT, U20, JEONSE, GU, 9_000),  # 동 행이 없어서 구 행으로 채운다
    ]
    merged = merge_dong_and_gu(dong_rows, gu_rows)
    assert {(r.building_type, r.level, r.deposit_manwon) for r in merged} == {
        (OFFICETEL, DONG, 20_000),
        (APT, GU, 9_000),
    }


def test_merge_keeps_jeonse_and_monthly_separate():
    dong_rows = [row(OFFICETEL, A20_40, JEONSE, DONG, 20_000)]
    gu_rows = [row(OFFICETEL, A20_40, MONTHLY, GU, 1_000)]
    assert len(merge_dong_and_gu(dong_rows, gu_rows)) == 2  # 거래 유형이 다르면 다른 조합


def test_build_candidates_attaches_gu_prices_commute_and_scores():
    info = DongInfo(DONG_A, GU_CODE, "테스트구", "가동")
    candidates = build_candidates(
        [(info, {"SAFETY": 70.0})],
        dong_prices={},
        gu_prices={GU_CODE: [row(APT, U20, JEONSE, GU, 9_000)]},
        commute_minutes={DONG_A: 25},
    )
    c = candidates[0]
    assert (c.bjd_code, c.commute_minutes, c.factor_scores) == (DONG_A, 25, {"SAFETY": 70.0})
    assert [p.level for p in c.prices] == [GU]


def test_dong_without_commute_gets_none():
    info = DongInfo(DONG_A, GU_CODE, "테스트구", "가동")
    c = build_candidates([(info, {})], {}, {}, commute_minutes={})[0]
    assert c.commute_minutes is None  # ranking이 통근 필터에서 뺀다


# ---------- DB 읽기 ----------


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


def _stat(level, region_code, deposit, building=OFFICETEL):
    return {
        "level": level,
        "region_code": region_code,
        "building_type": building,
        "area_band": A20_40,
        "rent_type": JEONSE,
        "period_start": date(2024, 12, 16),
        "period_end": date(2026, 12, 15),
        "sample_count": 7,
        "median_deposit_manwon": deposit,
        "p25_deposit_manwon": deposit - 1_000,
        "p75_deposit_manwon": deposit + 1_000,
    }


@pytest.mark.db
@pytest.mark.anyio
async def test_load_recommend_inputs_reads_active_dongs_with_prices(conn) -> None:
    for code, active in ((DONG_A, True), (DONG_B, True), (DONG_OFF, False)):
        await conn.execute(
            RegionDong.__table__.insert().values(
                bjd_code=code,
                gu_code=GU_CODE,
                gu_name="테스트구",
                dong_name=code,
                factor_scores={"SAFETY": 60.0},
                is_active=active,
            )
        )
    await conn.execute(
        MarketPriceStat.__table__.insert(),
        [_stat(DONG, DONG_A, 20_000), _stat(GU, GU_CODE, 25_000), _stat(GU, GU_CODE, 9_000, APT)],
    )

    inputs = await load_recommend_inputs(conn, {DONG_A: 20, DONG_B: 35})
    ours = {c.bjd_code: c for c in inputs.candidates if c.bjd_code.startswith("9999")}

    assert set(ours) == {DONG_A, DONG_B}  # 거래 0건 동(DONG_OFF)은 빠진다
    a_prices = {(p.building_type, p.level, p.deposit_manwon) for p in ours[DONG_A].prices}
    assert a_prices == {(OFFICETEL, DONG, 20_000), (APT, GU, 9_000)}
    b_prices = {(p.building_type, p.level, p.deposit_manwon) for p in ours[DONG_B].prices}
    assert b_prices == {(OFFICETEL, GU, 25_000), (APT, GU, 9_000)}  # 동 시세가 없어 전부 구
    assert ours[DONG_A].prices[0].p25_deposit_manwon is not None  # 추정 범위도 읽는다
    assert ours[DONG_B].commute_minutes == 35
    assert inputs.dongs[DONG_A].gu_name == "테스트구"
    assert inputs.price_period_end == date(2026, 12, 15)


@pytest.mark.db
@pytest.mark.anyio
async def test_load_latest_rate_picks_newest_month(conn) -> None:
    await conn.execute(
        BaseRate.__table__.insert(),
        [
            {"base_month": "9998-12", "rate": Decimal("2.10"), "source": "test"},
            {"base_month": "9999-01", "rate": Decimal("2.20"), "source": "test"},
        ],
    )
    rate = await load_latest_rate(conn)
    assert (rate.base_month, rate.rate_pct) == ("9999-01", Decimal("2.20"))
