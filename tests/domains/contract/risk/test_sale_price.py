"""매매 시세 산정 테스트 (설계서 7.1절). 모든 값은 합성 데이터다.

계산과 산정 순서는 DB 없이 확인한다(시세 표 읽기를 가짜로 바꿈).
시세 표 SQL은 `-m db`로 실제 DB에서 확인하고, 끝나면 되돌려 로컬 데이터를 바꾸지 않는다.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import dispose_engine, get_engine
from app.domains.contract.building.building_analyzer import (
    AREA_EXCLUSIVE,
    AREA_TOTAL,
    SALE_APT,
    SALE_DETACHED,
    SaleTarget,
)
from app.domains.contract.risk import sale_price
from app.domains.contract.risk.sale_price import (
    BASIS_TRADE_MEDIAN,
    BASIS_UNAVAILABLE,
    SCOPE_SAME_BUILDING,
    SCOPE_SAME_DONG,
    SCOPE_SAME_GU,
    SalePrice,
    Trade,
    estimate_sale_price,
    price_from_trades,
    to_trade_jibun,
    years_before,
)

TODAY = date(2026, 12, 25)
DONG = "1100000001"  # 합성 법정동코드 (실제 코드 형식만 맞춤). 앞 5자리 11000이 구
DONG_SAME_GU = "1100000002"  # 같은 구의 다른 동
DONG_OTHER_GU = "1120000001"  # 다른 구의 동
CODE = {"admCd": DONG, "mtYn": "0", "bun": "0999", "ji": "0001"}  # 합성 주소 코드 → 지번 999-1
APT_84 = SaleTarget(SALE_APT, 84.0, AREA_EXCLUSIVE)
LOADED_AT = datetime(2026, 12, 24, 16, 0, tzinfo=UTC)  # 시세 표 적재 시각


def _trades(*prices_and_areas: tuple[int, str]) -> list[Trade]:
    return [Trade(price, Decimal(area)) for price, area in prices_and_areas]


# ---------------------------------------------------------------- 지번·날짜


@pytest.mark.parametrize(
    ("bun", "ji", "mt_yn", "expected"),
    [
        ("0999", "0001", "0", "999-1"),
        ("0999", "0000", "0", "999"),  # 부번이 0이면 본번만
        ("0069", "0001", "1", "산69-1"),  # 산 지번
        ("0069", "", "1", "산69"),
        ("0000", "0000", "0", None),  # 본번 0은 지번이 아님
        ("", "0001", "0", None),
        ("09a9", "0001", "0", None),
    ],
)
def test_to_trade_jibun_matches_trade_table_format(bun, ji, mt_yn, expected):
    assert to_trade_jibun(bun, ji, mt_yn) == expected


def test_years_before_moves_leap_day_to_feb_28():
    assert years_before(TODAY, 2) == date(2024, 12, 25)
    assert years_before(date(2028, 2, 29), 2) == date(2026, 2, 28)


# ---------------------------------------------------------------- 중앙값 계산


def test_price_from_trades_uses_median_per_m2_with_area():
    """㎡당 거래가 중앙값 × 대상 면적. 거래가는 만원 → 원."""
    # ㎡당 1,000만·1,200만·1,500만 원 → 중앙값 1,200만 원 × 84㎡
    trades = _trades((100_000, "100"), (120_000, "100"), (150_000, "100"))

    assert price_from_trades(trades, 84.0) == (1_008_000_000, True)


def test_price_from_trades_averages_middle_values_when_even():
    # ㎡당 1,000만·1,100만·1,300만·2,000만 원 → 중앙값 1,200만 원
    trades = _trades((100_000, "100"), (110_000, "100"), (130_000, "100"), (200_000, "100"))

    assert price_from_trades(trades, 50.0) == (600_000_000, True)


def test_price_from_trades_uses_median_price_without_area():
    """면적이 없으면 거래가 중앙값을 그대로 쓰고, 면적 보정 없음으로 표시한다."""
    trades = _trades((90_000, "59"), (100_000, "84"), (130_000, "114"))

    assert price_from_trades(trades, None) == (1_000_000_000, False)


def test_price_from_trades_stays_exact_without_area_when_even():
    """거래가 중앙값도 짝수 개면 가운데 두 값의 평균이다. 원 단위로 정확히 계산한다."""
    trades = _trades((90_001, "59"), (100_002, "84"))

    assert price_from_trades(trades, None) == (950_015_000, False)


# ---------------------------------------------------------------- 산정 순서 (DB 없음)


@pytest.fixture
def fake_trades(monkeypatch):
    """시세 표 읽기를 가짜로 바꾼다. 범위(scope)마다 돌려줄 거래를 넣는다."""
    found = {SCOPE_SAME_BUILDING: [], SCOPE_SAME_DONG: [], SCOPE_SAME_GU: [], "calls": []}

    async def fetch(session, scope, bjd_code, building_type, since, until, jibun=None):
        found["calls"].append(
            {
                "scope": scope,
                "building_type": building_type,
                "since": since,
                "until": until,
                "jibun": jibun,
            }
        )
        return found[scope]

    monkeypatch.setattr(sale_price, "_fetch_trades", fetch)
    return found


async def _estimate(**overrides) -> SalePrice:
    kwargs = {"address_code": CODE, "target": APT_84, "today": TODAY}
    kwargs.update(overrides)
    return await estimate_sale_price(None, **kwargs)


@pytest.mark.anyio
async def test_estimate_uses_same_building_with_one_trade(fake_trades):
    fake_trades[SCOPE_SAME_BUILDING] = _trades((84_000, "84"))

    result = await _estimate()

    assert result == SalePrice(BASIS_TRADE_MEDIAN, 840_000_000, SCOPE_SAME_BUILDING, 1, True)
    # 최근 2년, 같은 유형, 시세 표 지번 모양으로 찾는다
    assert fake_trades["calls"][0] == {
        "scope": SCOPE_SAME_BUILDING,
        "building_type": SALE_APT,
        "since": date(2024, 12, 25),
        "until": TODAY,
        "jibun": "999-1",
    }


@pytest.mark.anyio
async def test_estimate_falls_back_to_same_dong_with_three_trades(fake_trades):
    fake_trades[SCOPE_SAME_DONG] = _trades((80_000, "80"), (90_000, "90"), (100_000, "100"))

    result = await _estimate()

    assert result == SalePrice(BASIS_TRADE_MEDIAN, 840_000_000, SCOPE_SAME_DONG, 3, True)


@pytest.mark.anyio
async def test_estimate_falls_back_to_same_gu_with_five_trades(fake_trades):
    """같은 동이 3건 미만이면 같은 구 5건 이상으로 추정한다."""
    fake_trades[SCOPE_SAME_DONG] = _trades((80_000, "80"), (90_000, "90"))
    fake_trades[SCOPE_SAME_GU] = _trades(
        (70_000, "70"), (80_000, "80"), (90_000, "90"), (100_000, "100"), (110_000, "110")
    )

    result = await _estimate()

    assert result == SalePrice(BASIS_TRADE_MEDIAN, 840_000_000, SCOPE_SAME_GU, 5, True)
    assert [call["scope"] for call in fake_trades["calls"]] == [
        SCOPE_SAME_BUILDING,
        SCOPE_SAME_DONG,
        SCOPE_SAME_GU,
    ]


@pytest.mark.anyio
async def test_estimate_is_unavailable_with_two_dong_and_four_gu_trades(fake_trades):
    fake_trades[SCOPE_SAME_DONG] = _trades((80_000, "80"), (90_000, "90"))
    fake_trades[SCOPE_SAME_GU] = _trades(
        (70_000, "70"), (80_000, "80"), (90_000, "90"), (100_000, "100")
    )

    assert await _estimate() == SalePrice(BASIS_UNAVAILABLE)


@pytest.mark.anyio
async def test_estimate_skips_same_building_for_detached(fake_trades):
    """단독·다가구는 시세 표에 지번이 없어 같은 동부터 찾고, 연면적을 곱한다."""
    fake_trades[SCOPE_SAME_BUILDING] = _trades((1, "1"))  # 읽히면 안 되는 값
    fake_trades[SCOPE_SAME_DONG] = _trades((150_000, "300"), (200_000, "400"), (250_000, "500"))

    result = await _estimate(target=SaleTarget(SALE_DETACHED, 200.0, AREA_TOTAL))

    assert result == SalePrice(BASIS_TRADE_MEDIAN, 1_000_000_000, SCOPE_SAME_DONG, 3, True)
    assert [call["scope"] for call in fake_trades["calls"]] == [SCOPE_SAME_DONG]


@pytest.mark.anyio
async def test_estimate_uses_median_price_without_area(fake_trades):
    fake_trades[SCOPE_SAME_BUILDING] = _trades((90_000, "59"), (100_000, "84"), (130_000, "114"))

    result = await _estimate(target=SaleTarget(SALE_APT, None, None))

    assert result == SalePrice(BASIS_TRADE_MEDIAN, 1_000_000_000, SCOPE_SAME_BUILDING, 3, False)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "overrides",
    [
        {"target": SaleTarget()},  # 건물 유형 대응 없음(비주거·확정 실패)
        {"address_code": None},  # 주소 코드가 없음(업로드에서 필수지만 방어)
        {"address_code": {"admCd": None, "mtYn": None, "bun": None, "ji": None}},
    ],
)
async def test_estimate_is_unavailable_without_type_or_code(fake_trades, overrides):
    fake_trades[SCOPE_SAME_BUILDING] = _trades((100_000, "84"))

    assert await _estimate(**overrides) == SalePrice(BASIS_UNAVAILABLE)
    assert fake_trades["calls"] == []


def test_data_version_follows_basis():
    """설계서 7.4절: 실거래는 sale:<적재일>, 시세 없음이면 없음."""
    trade = SalePrice(BASIS_TRADE_MEDIAN, 1, SCOPE_SAME_DONG, 3, True, date(2026, 12, 17))

    assert trade.data_version == "sale:2026-12-17"
    assert SalePrice(BASIS_UNAVAILABLE).data_version is None


@pytest.mark.anyio
async def test_estimate_keeps_latest_loaded_and_deal_dates(fake_trades):
    """계산에 쓴 거래 중 가장 최근 적재일(data_version)과 가장 최근 계약일(보고서용)을 남긴다."""
    fake_trades[SCOPE_SAME_BUILDING] = [
        Trade(84_000, Decimal("84"), date(2026, 12, 16), date(2026, 9, 3)),
        Trade(86_000, Decimal("84"), date(2026, 12, 17), date(2025, 2, 10)),
    ]

    result = await _estimate()

    assert result.loaded_on == date(2026, 12, 17)
    assert result.latest_deal_date == date(2026, 9, 3)
    assert result.data_version == "sale:2026-12-17"


@pytest.mark.anyio
async def test_estimate_is_unavailable_on_db_error(monkeypatch):
    """시세 표를 읽지 못해도 멈추지 않고 시세 없음으로 돌려준다."""

    async def broken(*args, **kwargs):
        raise OperationalError("SELECT", {}, ConnectionRefusedError())

    monkeypatch.setattr(sale_price, "_fetch_trades", broken)

    assert await _estimate() == SalePrice(BASIS_UNAVAILABLE)


# ---------------------------------------------------------------- 시세 표 SQL (DB)


@pytest.fixture
async def session():
    """실제 DB에 넣어 보고 끝나면 되돌린다. 합성 동 세 개와 거래 몇 건을 넣는다."""
    engine = get_engine()
    async with engine.connect() as connection:
        trans = await connection.begin()
        try:
            async with AsyncSession(bind=connection) as db_session:
                for code, dong_name in (
                    (DONG, "합성동"),
                    (DONG_SAME_GU, "합성이동"),
                    (DONG_OTHER_GU, "다른구동"),
                ):
                    await db_session.execute(
                        text(
                            "INSERT INTO jipge_ai.region_dongs"
                            " (bjd_code, gu_code, gu_name, dong_name)"
                            " VALUES (:code, :gu, '합성구', :name)"
                        ),
                        {"code": code, "gu": code[:5], "name": dong_name},
                    )
                rows = [
                    # (동, 유형, 지번, 면적, 거래가 만원, 계약일)
                    # 적재 시각은 모두 LOADED_AT (UTC 12/24 16시 = 한국 12/25)
                    (DONG, SALE_APT, "999-1", "84", 84_000, date(2026, 6, 1)),  # 같은 건물
                    (DONG, SALE_APT, "999-1", "84", 1, date(2024, 12, 24)),  # 2년보다 오래됨
                    (DONG, SALE_APT, "10", "84", 90_000, date(2026, 1, 1)),  # 같은 동 다른 건물
                    (DONG, SALE_APT, "11", "84", 100_000, date(2025, 1, 1)),
                    (DONG, "OFFICETEL", "999-1", "30", 1, date(2026, 6, 1)),  # 다른 유형
                    (DONG, SALE_APT, "12", "0", 1, date(2026, 6, 1)),  # 면적 0은 빼고 읽는다
                    (DONG, SALE_APT, "999-1", "84", 1, date(2026, 12, 26)),  # 미래 계약일은 뺀다
                    (DONG_SAME_GU, SALE_APT, "20", "84", 95_000, date(2026, 3, 1)),  # 같은 구
                    (DONG_SAME_GU, SALE_APT, "21", "84", 105_000, date(2026, 4, 1)),
                    (DONG_OTHER_GU, SALE_APT, "30", "84", 1, date(2026, 5, 1)),  # 다른 구
                ]
                for code, building_type, jibun, area, price, deal_date in rows:
                    await db_session.execute(
                        text(
                            "INSERT INTO jipge_ai.sale_transactions"
                            " (bjd_code, building_type, jibun, exclusive_area, price_manwon,"
                            " deal_date, collected_at)"
                            " VALUES (:code, :type, :jibun, :area, :price, :deal_date, :loaded)"
                        ),
                        {
                            "code": code,
                            "type": building_type,
                            "jibun": jibun,
                            "area": Decimal(area),
                            "price": price,
                            "deal_date": deal_date,
                            "loaded": LOADED_AT,
                        },
                    )
                yield db_session
        finally:
            await trans.rollback()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_fetch_trades_reads_same_building_within_two_years(session):
    trades = await sale_price._fetch_trades(
        session, SCOPE_SAME_BUILDING, DONG, SALE_APT, date(2024, 12, 25), TODAY, "999-1"
    )

    # 적재 시각은 한국 날짜로 바뀐다(UTC 12/24 16시 → 12/25)
    assert trades == [Trade(84_000, Decimal("84.00"), date(2026, 12, 25), date(2026, 6, 1))]


@pytest.mark.db
@pytest.mark.anyio
async def test_fetch_trades_reads_same_dong_same_type(session):
    trades = await sale_price._fetch_trades(
        session, SCOPE_SAME_DONG, DONG, SALE_APT, date(2024, 12, 25), TODAY
    )

    assert sorted(t.price_manwon for t in trades) == [84_000, 90_000, 100_000]


@pytest.mark.db
@pytest.mark.anyio
async def test_fetch_trades_reads_same_gu_only(session):
    """법정동코드 앞 5자리가 같은 동만 읽는다. 다른 구 거래는 빠진다."""
    trades = await sale_price._fetch_trades(
        session, SCOPE_SAME_GU, DONG, SALE_APT, date(2024, 12, 25), TODAY
    )

    assert sorted(t.price_manwon for t in trades) == [84_000, 90_000, 95_000, 100_000, 105_000]


@pytest.mark.db
@pytest.mark.anyio
async def test_estimate_uses_real_table(session):
    result = await estimate_sale_price(session, address_code=CODE, target=APT_84, today=TODAY)

    assert result == SalePrice(
        BASIS_TRADE_MEDIAN,
        840_000_000,
        SCOPE_SAME_BUILDING,
        1,
        True,
        date(2026, 12, 25),
        date(2026, 6, 1),
    )
    assert result.data_version == "sale:2026-12-25"
