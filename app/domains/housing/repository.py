"""추천에 쓸 데이터를 DB에서 읽는다. (ai #41, 담당: 혜빈)

ranking.py는 DB를 모르고 계산만 한다. 이 파일이 DB 행을 ranking.py의 모양(Candidate, PriceRow)으로
바꿔 준다. 읽기만 하고 쓰지 않는다.

읽는 테이블 (모두 jipge_ai 스키마, 배치가 채운다)
- region_dongs: 추천 대상 동. 거래 0건 동(is_active = false)은 뺀다 (설계서 3)
- market_price_stats: 동·구 시세. 배치가 매번 통째로 바꿔 넣어서 기간은 하나뿐이다
- base_rates: 정기예금 금리. 가장 최근 월 하나만 쓴다 (설계서 5.2·6)

동 시세 vs 구 시세 (설계서 4.1)
- 같은 주택 유형 × 면적 × 거래 유형 조합에 동 거래가 5건 이상이면 동 시세(DONG) 행이 있다.
- 동 행이 없는 조합은 그 동이 속한 구의 시세(GU) 행으로 채운다. 구도 5건 미만이면 그 조합은 없다.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domains.housing.models import (
    AreaBand,
    BaseRate,
    BuildingType,
    MarketPriceStat,
    PriceLevel,
    RegionDong,
    RentType,
)
from app.domains.housing.ranking import Candidate, PriceRow


@dataclass(frozen=True)
class DongInfo:
    """카드에 보여 줄 동 이름과 구 코드. 공고 연결(REQ-028)에 구 코드를 쓴다."""

    bjd_code: str
    gu_code: str
    gu_name: str
    dong_name: str


@dataclass(frozen=True)
class RateInfo:
    """정기예금 금리 최신 월. 카드에 "2026-10 기준 3.56%"처럼 기준 월을 같이 보여 준다 (REQ-025)."""

    base_month: str  # YYYY-MM
    rate_pct: Decimal  # 연 %


@dataclass(frozen=True)
class RecommendInputs:
    """추천 한 번에 필요한 DB 데이터 묶음."""

    candidates: list[Candidate]  # 추천 대상 동 전부 (통근 시간 포함)
    dongs: dict[str, DongInfo]  # {동 코드: 이름 정보}
    price_period_end: date | None  # 시세 기간 마지막 날 (data_version에 쓴다). 시세가 없으면 None


# 조합 = (주택 유형, 면적 구간, 거래 유형). 동 시세와 구 시세를 맞춰 볼 때 쓰는 열쇠
Combo = tuple[BuildingType, AreaBand, RentType]


def _combo(row: PriceRow) -> Combo:
    return (row.building_type, row.area_band, row.rent_type)


def merge_dong_and_gu(dong_rows: Iterable[PriceRow], gu_rows: Iterable[PriceRow]) -> list[PriceRow]:
    """동 시세를 먼저 쓰고, 동 시세가 없는 조합만 구 시세로 채운다.

    예: 청량리동에 "오피스텔 20~40㎡ 전세" 동 행이 있으면 그것을 쓰고,
    "아파트 20㎡ 이하 전세"는 동 행이 없으면 동대문구 행을 쓴다.
    """
    merged = {_combo(r): r for r in gu_rows}  # 구 시세를 먼저 깔고
    merged.update({_combo(r): r for r in dong_rows})  # 같은 조합은 동 시세로 덮어쓴다
    # 순서를 정해 두면 같은 데이터로 항상 같은 결과가 나온다
    return sorted(merged.values(), key=lambda r: (r.rent_type, r.building_type, r.area_band))


# market_price_stats에서 읽을 컬럼
PRICE_COLUMNS = (
    MarketPriceStat.level,
    MarketPriceStat.region_code,
    MarketPriceStat.building_type,
    MarketPriceStat.area_band,
    MarketPriceStat.rent_type,
    MarketPriceStat.period_end,
    MarketPriceStat.sample_count,
    MarketPriceStat.median_deposit_manwon,
    MarketPriceStat.median_rent_manwon,
    MarketPriceStat.p25_deposit_manwon,
    MarketPriceStat.p75_deposit_manwon,
    MarketPriceStat.p25_rent_manwon,
    MarketPriceStat.p75_rent_manwon,
)


def to_price_row(stat: Row) -> PriceRow:
    """market_price_stats 한 줄 → PriceRow. 문자열 컬럼을 enum으로 바꾼다."""
    return PriceRow(
        building_type=BuildingType(stat.building_type),
        area_band=AreaBand(stat.area_band),
        rent_type=RentType(stat.rent_type),
        level=PriceLevel(stat.level),
        sample_count=stat.sample_count,
        deposit_manwon=stat.median_deposit_manwon,
        rent_manwon=stat.median_rent_manwon,
        p25_deposit_manwon=stat.p25_deposit_manwon,
        p75_deposit_manwon=stat.p75_deposit_manwon,
        p25_rent_manwon=stat.p25_rent_manwon,
        p75_rent_manwon=stat.p75_rent_manwon,
    )


def build_candidates(
    dongs: Iterable[tuple[DongInfo, Mapping[str, float]]],
    dong_prices: Mapping[str, list[PriceRow]],
    gu_prices: Mapping[str, list[PriceRow]],
    commute_minutes: Mapping[str, int],
) -> list[Candidate]:
    """동마다 시세(동 + 구 보충)·통근 시간·생활 지표를 묶어 Candidate를 만든다.

    통근 시간이 없는 동(좌표가 없는 동 등)은 None이 되어 ranking.py가 통근 필터에서 뺀다.
    """
    return [
        Candidate(
            bjd_code=info.bjd_code,
            prices=merge_dong_and_gu(
                dong_prices.get(info.bjd_code, []), gu_prices.get(info.gu_code, [])
            ),
            commute_minutes=commute_minutes.get(info.bjd_code),
            factor_scores=dict(scores),
        )
        for info, scores in dongs
    ]


# ---------- DB 읽기 ----------


async def load_active_dongs(conn: AsyncConnection) -> list[tuple[DongInfo, dict[str, float]]]:
    """추천 대상 동(is_active)과 생활 지표 점수. 동 코드 순."""
    rows = await conn.execute(
        select(
            RegionDong.bjd_code,
            RegionDong.gu_code,
            RegionDong.gu_name,
            RegionDong.dong_name,
            RegionDong.factor_scores,
        )
        .where(RegionDong.is_active.is_(True))
        .order_by(RegionDong.bjd_code)
    )
    return [
        (DongInfo(r.bjd_code, r.gu_code, r.gu_name, r.dong_name), r.factor_scores or {})
        for r in rows
    ]


async def load_prices(
    conn: AsyncConnection,
) -> tuple[dict[str, list[PriceRow]], dict[str, list[PriceRow]], date | None]:
    """시세를 동 코드별·구 코드별로 나눠 읽는다. (동 시세, 구 시세, 기간 마지막 날)"""
    dong_prices: dict[str, list[PriceRow]] = defaultdict(list)
    gu_prices: dict[str, list[PriceRow]] = defaultdict(list)
    period_end = None
    for stat in await conn.execute(select(*PRICE_COLUMNS)):
        target = dong_prices if stat.level == PriceLevel.DONG else gu_prices
        target[stat.region_code].append(to_price_row(stat))
        period_end = max(period_end or stat.period_end, stat.period_end)
    return dict(dong_prices), dict(gu_prices), period_end


async def load_latest_rate(conn: AsyncConnection) -> RateInfo | None:
    """가장 최근 월의 정기예금 금리. 한 번도 받은 적이 없으면 None."""
    row = (
        await conn.execute(
            select(BaseRate.base_month, BaseRate.rate)
            .order_by(BaseRate.base_month.desc())  # YYYY-MM 문자열이라 글자 순 = 날짜 순
            .limit(1)
        )
    ).first()
    return RateInfo(row.base_month, row.rate) if row else None


async def load_recommend_inputs(
    conn: AsyncConnection, commute_minutes: Mapping[str, int]
) -> RecommendInputs:
    """추천에 쓸 동·시세를 읽어 Candidate 목록으로 만든다.

    commute_minutes: {동 코드: 통근 분}. commute.get_commute_minutes()의 결과를 그대로 넘긴다.
    """
    dongs = await load_active_dongs(conn)
    dong_prices, gu_prices, period_end = await load_prices(conn)
    return RecommendInputs(
        candidates=build_candidates(dongs, dong_prices, gu_prices, commute_minutes),
        dongs={info.bjd_code: info for info, _ in dongs},
        price_period_end=period_end,
    )
