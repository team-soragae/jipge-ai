"""매매 시세 산정. (ai #122, 담당: 화영)

보증금 비율(DEPOSIT_RATIO)에 쓸 매매 시세를 구한다(설계서 7.1절).

산정 순서
    1. 같은 건물·같은 유형 최근 2년 매매 1건 이상        → TRADE_MEDIAN (SAME_BUILDING)
    2. 같은 법정동·같은 유형 최근 2년 매매 3건 이상      → TRADE_MEDIAN (SAME_DONG)
    3. 같은 구·같은 유형 최근 2년 매매 5건 이상          → TRADE_MEDIAN (SAME_GU, 추정)
    4. 없음                                           → UNAVAILABLE
    3은 연립·다세대, 단독·다가구처럼 거래가 적은 유형을 위해 둔다. 지역추천 시세도 동 거래가
    부족하면 같은 구로 추정한다(지역추천 설계서 4.1절, 5건 기준). 보고서에는 추정이라고 보여 준다.
    시세는 사용자에게 받지 않는다. 서비스는 세입자 대상이라
    사용자가 넣는 값은 계약 조건(보증금)뿐이다.
    실거래로 시세를 구하지 못하면 보증금 비율은 확인 불가(UNKNOWN)가 된다.

"같은 건물"의 뜻
    시세 표에는 건물을 가리키는 번호가 없어서 설계서 7.1절대로 법정동코드 + 지번 + 유형이 같으면
    같은 건물로 본다. 한 필지에 같은 유형 건물이 여럿이면 섞일 수 있지만, 아파트 단지처럼 대부분
    같은 단지·같은 건물이다. ㎡당 가격으로 계산해서 평형 차이의 영향도 줄인다.

시세 계산
    면적이 있으면 ㎡당 거래가 중앙값 × 대상 면적, 없으면 거래가 중앙값.
    거래가는 만원 단위라 원으로 바꾼다.
    계산에 쓴 거래 중 가장 최근 계약일(latest_deal_date)도 돌려준다. 판정에는 쓰지 않고, 보고서에서
    "가장 최근 거래 2026-06"처럼 보여 줘 사용자가 시세가 얼마나 최근인지 판단하게 한다.

데이터 버전 (설계서 7.4절 data_version)
    "sale:<시세 적재일>" (계산에 쓴 거래 중 가장 최근 적재일, 한국 날짜). 시세 없음이면 없음

건너뛰는 경우
    - 건물 유형이 대응 없음(비주거 등)이거나 건물·호실을 확정하지 못함: 1~3을 건너뛴다
      잘못된 유형으로 시세를 잡지 않기 위해서다(설계서 7.1.1절)
    - 단독·다가구(DETACHED): 시세 표에 지번이 없어서 1을 건너뛴다
    - 주소 코드가 없음(업로드에서 필수라 보통은 있음): 시세 표를 찾을 수 없어 1~3을 건너뛴다
    - 서울 밖 주소: 시세 표에 거래가 없어 자연히 4가 된다

시세 표(sale_transactions)는 housing 배치가 채우고 여기서는 읽기만 한다.
도메인 간 import 금지(AGENTS.md 3절)라 housing 모델을 쓰지 않고 SQL로 읽는다.
주소·지번은 로그에 남기지 않는다(NFR-017).

호출 흐름
    estimate_sale_price(session, ...)
     ├─ to_trade_jibun(bun, ji, mt_yn)     주소 코드 → 시세 표 지번 모양
     ├─ _fetch_trades(session, scope, ...) 시세 표에서 범위(건물·동·구)별 최근 2년 거래 읽기
     └─ price_from_trades(trades, area)    중앙값으로 시세 계산
"""

import logging
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import DB_SCHEMA
from app.domains.contract.building.building_analyzer import SALE_DETACHED, SaleTarget

logger = logging.getLogger(__name__)

# 시세 산정 근거 (설계서 7.1절 salePrice.basis)
BASIS_TRADE_MEDIAN = "TRADE_MEDIAN"  # 실거래 중앙값
BASIS_UNAVAILABLE = "UNAVAILABLE"  # 시세 없음

# 실거래를 찾은 범위
SCOPE_SAME_BUILDING = "SAME_BUILDING"  # 같은 건물
SCOPE_SAME_DONG = "SAME_DONG"  # 같은 법정동
SCOPE_SAME_GU = "SAME_GU"  # 같은 구(추정)

LOOKBACK_YEARS = 2  # 최근 몇 년 거래를 쓸지
MIN_SAME_BUILDING_TRADES = 1  # 같은 건물은 1건 이상이면 쓴다
MIN_SAME_DONG_TRADES = 3  # 같은 동은 3건 이상이어야 쓴다(적으면 한두 건에 휘둘림)
# 같은 구는 범위가 넓어 동네마다 가격 차이가 섞이므로 조금 더 모은다. 지역추천 구 추정과 같은 5건
MIN_SAME_GU_TRADES = 5
GU_CODE_LENGTH = 5  # 법정동코드 앞 5자리가 구 코드(region_dongs.gu_code도 같은 값)

WON_PER_MANWON = 10_000  # 시세 표 거래가(만원) → 원
WON_STEP = Decimal("1")  # 시세는 원 단위로 반올림한다

# 적재일을 한국 날짜로 바꿀 때 쓴다. 한국은 서머타임이 없어 +9시간 고정이다
# (ZoneInfo는 Windows에서 tzdata 없이 실패해서 쓰지 않는다)
KST = timezone(timedelta(hours=9))

# 시세 표 읽기. 컬럼: app/domains/housing/README.md 4절
# 면적이 0인 거래는 ㎡당 가격을 낼 수 없어 뺀다
# 계약일은 오늘까지만 본다. 잘못 들어온 미래 날짜 거래가 시세에 섞이지 않게 한다
_TRADES_SQL = f"""
SELECT price_manwon, exclusive_area, deal_date, collected_at
FROM {DB_SCHEMA}.sale_transactions
WHERE building_type = :building_type
  AND deal_date >= :since
  AND deal_date <= :until
  AND exclusive_area > 0
"""
# 범위마다 붙는 조건
_SQL_BY_SCOPE = {
    SCOPE_SAME_BUILDING: _TRADES_SQL + "  AND bjd_code = :bjd_code\n  AND jibun = :jibun\n",
    SCOPE_SAME_DONG: _TRADES_SQL + "  AND bjd_code = :bjd_code\n",
    SCOPE_SAME_GU: _TRADES_SQL + f"  AND LEFT(bjd_code, {GU_CODE_LENGTH}) = :gu_code\n",
}


@dataclass(frozen=True)
class Trade:
    """매매 거래 한 건(시세 표 한 행)."""

    price_manwon: int  # 거래가(만원)
    # ㎡. 집합건물은 전용면적, 단독·다가구는 연면적(시세 표 exclusive_area: housing 배치가
    # 단독·다가구는 연면적 totalFloorAr을 넣는다. parse_trade.py)
    area: Decimal
    loaded_on: date | None = None  # 시세 표에 적재된 날(한국 날짜). data_version에 쓴다
    deal_date: date | None = None  # 계약일


@dataclass(frozen=True)
class SalePrice:
    """산정한 매매 시세. amount_krw가 None이면 시세 없음(UNAVAILABLE).

    카드 salePrice {amountKrw, basis}와 같은 이름을 쓴다(설계서 9.2절).
    """

    basis: str  # TRADE_MEDIAN / UNAVAILABLE
    amount_krw: int | None = None  # 원
    # 실거래 범위. SAME_BUILDING / SAME_DONG / SAME_GU (실거래일 때만). SAME_GU는 추정으로 표시한다
    scope: str | None = None
    trade_count: int = 0  # 계산에 쓴 거래 수
    # ㎡당 중앙값 × 면적으로 계산했으면 True. False면 보고서에 "면적 보정 없음"을 표시한다
    area_adjusted: bool = False
    loaded_on: date | None = None  # 실거래일 때 계산에 쓴 거래의 가장 최근 적재일
    latest_deal_date: date | None = None  # 실거래일 때 계산에 쓴 거래의 가장 최근 계약일

    @property
    def data_version(self) -> str | None:
        """설계서 7.4절 data_version. 시세 없음이면 None."""
        if self.basis == BASIS_TRADE_MEDIAN and self.loaded_on is not None:
            return f"sale:{self.loaded_on.isoformat()}"
        return None


UNAVAILABLE = SalePrice(BASIS_UNAVAILABLE)


def to_trade_jibun(bun: str | None, ji: str | None, mt_yn: str | None) -> str | None:
    """주소 검색의 번·지·산 여부를 시세 표 지번 모양으로 바꾼다. 형식이 틀리면 None.

    예: ("0069", "0001", "1") → "산69-1"  산 지번이면 앞에 "산"
    """
    # 본번은 숫자여야 하고 0이면 지번이 아니다. 부번은 비어 있어도 된다(0으로 봄)
    if not bun or not bun.isdigit() or int(bun) == 0:
        return None
    if ji and not ji.isdigit():
        return None
    main = int(bun)
    sub = int(ji) if ji else 0
    jibun = f"{main}-{sub}" if sub else str(main)
    return f"산{jibun}" if mt_yn == "1" else jibun


def years_before(today: date, years: int) -> date:
    """today에서 years년 전 날짜. 2월 29일은 그해에 없으면 2월 28일로 맞춘다."""
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


def price_from_trades(trades: list[Trade], area: float | None) -> tuple[int, bool]:
    """거래 목록의 중앙값으로 시세(원)를 계산한다. (시세, 면적 보정 여부)를 돌려준다.

    면적이 있으면 ㎡당 거래가 중앙값 × 대상 면적, 없으면 거래가 중앙값이다.
    원 단위로 반올림한다. trades는 면적이 0보다 큰 거래여야 한다.
    trades가 비어 있으면 statistics.StatisticsError가 난다(부르는 쪽에서 거래 수를 먼저 확인한다).
    """
    if area and area > 0:
        per_m2 = median(Decimal(t.price_manwon * WON_PER_MANWON) / t.area for t in trades)
        price = per_m2 * Decimal(str(area))
        adjusted = True
    else:
        # Decimal로 계산한다. 정수 중앙값은 개수가 짝수면 float(소수)가 되어 오차가 생길 수 있다
        price = median(Decimal(t.price_manwon * WON_PER_MANWON) for t in trades)
        adjusted = False
    # 예상 가격을 지정된 원화 단위로 반올림하고 정수형으로 변환하여 반환
    return int(price.quantize(WON_STEP, rounding=ROUND_HALF_UP)), adjusted


async def _fetch_trades(
    session: AsyncSession,
    scope: str,
    bjd_code: str,
    building_type: str,
    since: date,
    until: date,
    jibun: str | None = None,
) -> list[Trade]:
    """시세 표에서 범위(scope)에 맞는 since부터 until까지 거래를 읽는다.

    SAME_BUILDING은 jibun이 있어야 한다. SAME_GU는 법정동코드 앞 5자리(구)로 찾는다.
    DB 오류는 그대로 올린다(estimate_sale_price가 받아서 시세 없음으로 바꾼다).
    """
    params: dict[str, Any] = {"building_type": building_type, "since": since, "until": until}
    if scope == SCOPE_SAME_GU:
        params["gu_code"] = bjd_code[:GU_CODE_LENGTH]
    else:
        params["bjd_code"] = bjd_code
    if scope == SCOPE_SAME_BUILDING:
        params["jibun"] = jibun
    rows = (await session.execute(text(_SQL_BY_SCOPE[scope]), params)).all()
    return [
        Trade(
            price_manwon=row.price_manwon,
            area=Decimal(row.exclusive_area),
            loaded_on=row.collected_at.astimezone(KST).date() if row.collected_at else None,
            deal_date=row.deal_date,
        )
        for row in rows
    ]


def _from_trades(trades: list[Trade], area: float | None, scope: str) -> SalePrice:
    """거래 목록으로 실거래 중앙값 시세를 만든다."""
    amount, adjusted = price_from_trades(trades, area)
    loaded = [t.loaded_on for t in trades if t.loaded_on is not None]
    dealt = [t.deal_date for t in trades if t.deal_date is not None]
    return SalePrice(
        basis=BASIS_TRADE_MEDIAN,
        amount_krw=amount,
        scope=scope,
        trade_count=len(trades),
        area_adjusted=adjusted,
        loaded_on=max(loaded) if loaded else None,
        latest_deal_date=max(dealt) if dealt else None,
    )


async def estimate_sale_price(
    session: AsyncSession,
    *,
    address_code: dict[str, Any] | None,
    target: SaleTarget,
    today: date,
) -> SalePrice:
    """매매 시세를 산정한다. 시세 표 조회에 실패해도 멈추지 않고 시세 없음으로 돌려준다.

    target: 건축물대장으로 정한 시세 유형·면적(building_analyzer.to_sale_target 결과)
    today: 오늘 날짜(한국 기준). "최근 2년"의 기준
    """
    bjd_code = (address_code or {}).get("admCd")
    if target.building_type is None or not bjd_code:
        return UNAVAILABLE

    since = years_before(today, LOOKBACK_YEARS)
    try:
        # 같은 건물. 단독·다가구는 국토부가 거래 지번을 가려서(예: "2**") 시세 표에
        # 지번이 비어 있다. 대상 집 지번을 알아도 비교할 수 없어 건너뛴다
        # 같은 건물 단계를 건너뛰고 같은 동 → 같은 구
        if target.building_type != SALE_DETACHED:
            jibun = to_trade_jibun(
                address_code.get("bun"), address_code.get("ji"), address_code.get("mtYn")
            )
            if jibun is not None:
                trades = await _fetch_trades(
                    session,
                    SCOPE_SAME_BUILDING,
                    bjd_code,
                    target.building_type,
                    since,
                    today,
                    jibun,
                )
                # 최소 거래 수를 채우면
                if len(trades) >= MIN_SAME_BUILDING_TRADES:
                    # 조회한 거래로 실거래 중앙값 시세를 만든다
                    return _from_trades(trades, target.area, SCOPE_SAME_BUILDING)

        # 같은 법정동 → 같은 구
        for scope, min_trades in (
            (SCOPE_SAME_DONG, MIN_SAME_DONG_TRADES),
            (SCOPE_SAME_GU, MIN_SAME_GU_TRADES),
        ):
            trades = await _fetch_trades(
                session, scope, bjd_code, target.building_type, since, today
            )
            if len(trades) >= min_trades:
                return _from_trades(trades, target.area, scope)
    except (SQLAlchemyError, OSError) as exc:
        # DB가 꺼져 있거나 연결이 끊겨 시세 표를 못 읽은 경우
        # 분석을 멈추지 않고 보증금 비율만 시세 없음으로 둔다
        # 실패가 아니라 대신 처리하고 계속 가는 것이라
        # ERROR가 아닌 WARNING으로 남긴다(코드 컨벤션 8절)
        logger.warning("시세 표 조회 실패 error=%s", type(exc).__name__)

    return UNAVAILABLE
