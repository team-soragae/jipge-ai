"""지역 추천 Tool 흐름. (ai #41, 담당: 혜빈)

부품을 순서대로 부르고 결과를 ToolResult 모양으로 옮긴다. 계산은 각 부품이 한다.

    ① 직장 위치 찾기   workplace.find_workplace     "강남역" → 좌표
    ② 통근 시간        commute.get_commute_minutes   동마다 몇 분 (Valkey 캐시)
    ③ 추천 데이터 읽기  repository.load_recommend_inputs / load_latest_rate
    ④ 순위 계산        ranking.rank_regions          거르기 → 점수 → 상위 5곳 / 완화 제안
    ⑤ 결과 만들기      이 파일                        만원 → 원, 기본값 기록, 버전

DB 연결과 Valkey는 인자로 받는다(테스트에서 바꿔 넣을 수 있게). 여는 곳은 tools.py·router.py다.
개인정보: 직장 위치 원문과 예산은 로그에 남기지 않는다(Tool 명세 11절).
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from fastapi import status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.exceptions import BadRequestError, JipgeError
from app.domains.housing import commute, repository, workplace
from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType
from app.domains.housing.ranking import (
    MANWON,
    Conditions,
    PriceRow,
    RankingResult,
    RentTypeAdvice,
    rank_regions,
)
from app.domains.housing.schemas import (
    EstimateRange,
    HousingRecommendData,
    HousingRecommendRequest,
    HousingRecommendResult,
    MarketPrice,
    RankingMethod,
    RegionRecommendation,
    RelaxSuggestion,
    TypeAdvice,
    WorkLocation,
)
from app.schemas.tool_result import Assumption, ResultBasis, SourceRef, ToolResultStatus

# 가중치·필터·완화 제안 규칙 버전. 규칙(설계서 5절)이 바뀌면 올린다
RULE_VERSION = "housing-rank-v1"

# 고르지 않았을 때 넣는 값 (Tool 명세 4·5절). 결과에 영향을 주므로 assumptions에 남긴다
DEFAULT_BUILDING_TYPES = tuple(BuildingType)
DEFAULT_AREA_BANDS = (AreaBand.UNDER_20, AreaBand.A20_40)

WEIGHT_PLACES = Decimal("0.0001")  # 가중치 소수 넷째 자리 (1/3 → 0.3333)
RATE_PLACES = Decimal("0.01")  # 전환율 소수 둘째 자리 (4.888… → 4.89)

MARKET_SOURCE_TITLE = "국토교통부 아파트·연립다세대·오피스텔·단독다가구 전월세 실거래가"
RATE_SOURCE_TITLE = "한국은행 예금은행 정기예금 금리(신규취급액 기준)"


class HousingDataUnavailableError(JipgeError):
    """시세나 금리가 한 번도 적재되지 않아 추천을 계산할 수 없음."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "UPSTREAM_UNAVAILABLE"
    message = "지금은 추천에 필요한 데이터를 불러올 수 없어요. 잠시 후 다시 시도해주세요."


# ---------------------------------------------------------------------------
# ⑤ 결과 만들기 (만원 → 원)
# ---------------------------------------------------------------------------


def _krw(manwon: int | None) -> int | None:
    return None if manwon is None else manwon * MANWON


def to_market_price(row: PriceRow) -> MarketPrice:
    """대표 조합 시세 한 줄을 원 단위 결과로 바꾼다. 구 추정이면 추정 범위를 붙인다."""
    is_monthly = row.rent_type == RentType.MONTHLY
    estimate = None
    if row.level == PriceLevel.GU:
        estimate = EstimateRange(
            deposit_p25_krw=_krw(row.p25_deposit_manwon),
            deposit_p75_krw=_krw(row.p75_deposit_manwon),
            monthly_rent_p25_krw=_krw(row.p25_rent_manwon) if is_monthly else None,
            monthly_rent_p75_krw=_krw(row.p75_rent_manwon) if is_monthly else None,
        )
    return MarketPrice(
        rent_type=row.rent_type,
        building_type=row.building_type,
        area_band=row.area_band,
        deposit_krw=row.deposit_manwon * MANWON,
        monthly_rent_krw=row.rent_manwon * MANWON if is_monthly else None,
        price_basis=row.level,
        sample_count=row.sample_count,
        estimate_range=estimate,
    )


def to_decimal(value: Fraction, places: Decimal) -> Decimal:
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        places, rounding=ROUND_HALF_UP
    )


def to_decimal_weight(weight: Fraction) -> Decimal:
    return to_decimal(weight, WEIGHT_PLACES)


def to_type_advice(advice: RentTypeAdvice, rate: repository.RateInfo) -> TypeAdvice:
    """전세·월세 추천을 결과 모양으로 바꾼다. 금리와 기준 월은 실제로 비교했을 때만 붙인다."""
    compared = advice.conversion_rate_pct is not None
    return TypeAdvice(
        recommended_type=advice.recommended_type,
        reason_code=advice.reason_code,
        conversion_rate=to_decimal(advice.conversion_rate_pct, RATE_PLACES) if compared else None,
        base_rate=rate.rate_pct if compared else None,
        base_month=rate.base_month if compared else None,
    )


def default_assumptions(req: HousingRecommendRequest, ranking: RankingResult) -> list[Assumption]:
    """기본값을 쓴 조건을 남긴다(Tool 명세 5절). 경로는 state 경로(camelCase)다."""
    assumptions = []
    if ranking.used_default_priorities:
        assumptions.append(
            Assumption(
                path="conditions.preferences",
                value=[p.value for p in ranking.priorities],
                reason_code="HOUSING_DEFAULT_PRIORITIES",
            )
        )
    if req.area_bands is None:
        assumptions.append(
            Assumption(
                path="conditions.housing.areaBands",
                value=[a.value for a in DEFAULT_AREA_BANDS],
                reason_code="HOUSING_DEFAULT_AREA_BANDS",
            )
        )
    if req.building_types is None:
        assumptions.append(
            Assumption(
                path="conditions.housing.buildingTypes",
                value=[b.value for b in DEFAULT_BUILDING_TYPES],
                reason_code="HOUSING_DEFAULT_BUILDING_TYPES",
            )
        )
    return assumptions


def build_result(
    req: HousingRecommendRequest,
    work: workplace.WorkLocation,
    inputs: repository.RecommendInputs,
    rate: repository.RateInfo,
    ranking: RankingResult,
) -> HousingRecommendResult:
    """순위 계산 결과를 ToolResult로 옮긴다. 수치는 바꾸지 않고 단위만 원으로 맞춘다."""
    regions = []
    for r in ranking.regions:
        dong = inputs.dongs[r.bjd_code]
        regions.append(
            RegionRecommendation(
                rank=r.rank,
                bjd_code=r.bjd_code,
                sigungu_code=dong.gu_code,
                sigungu_name=dong.gu_name,
                dong_name=dong.dong_name,
                commute_minutes=r.commute_minutes,
                market_prices=[to_market_price(p) for p in r.representative_prices],
                type_advice=to_type_advice(r.type_advice, rate),
                strength_factors=r.strengths,
            )
        )
    data = HousingRecommendData(
        method=RankingMethod.WEIGHTED,
        candidate_count=ranking.candidate_count,
        applied_weights={p: to_decimal_weight(w) for p, w in ranking.weights.items()},
        missing_factors=ranking.missing_factors,
        work_location=WorkLocation(kind=work.kind, label=work.label),
        regions=regions,
        relax_suggestions=[
            RelaxSuggestion(path=s.path, value=s.value, region_count=s.region_count)
            for s in ranking.relax_suggestions
        ],
    )
    return HousingRecommendResult(
        status=ToolResultStatus.OK if regions else ToolResultStatus.NO_RESULT,
        data=data,
        missing_fields=[],  # 필수 조건이 빠지면 Tool을 부르기 전에 Adapter가 묻는다(공통 계약 5.2)
        warnings=[],
        assumptions=default_assumptions(req, ranking),
        basis=ResultBasis(
            evaluation_date=req.execution_context.evaluation_date,
            sources=[
                SourceRef(title=MARKET_SOURCE_TITLE, as_of_date=inputs.price_period_end),
                SourceRef(title=RATE_SOURCE_TITLE, as_of_date=_month_start(rate.base_month)),
            ],
        ),
        rule_version=RULE_VERSION,
        # 따로 snapshot 체계가 없어서, 실제로 쓴 시세 기준일과 금리 월을 적는다
        data_version=f"market:{inputs.price_period_end}|rate:{rate.base_month}",
    )


def _month_start(base_month: str) -> date:
    """ "2026-10" → 2026-10-01."""
    return date.fromisoformat(f"{base_month}-01")


# ---------------------------------------------------------------------------
# 흐름
# ---------------------------------------------------------------------------


async def recommend_regions(
    conn: AsyncConnection, valkey: Redis, req: HousingRecommendRequest
) -> HousingRecommendResult:
    """조건에 맞는 서울 동네를 추천한다 (Tool 명세 docs/tools/housing_recommend_regions.md).

    Raises:
        BadRequestError: 아직 지원하지 않는 순위 방식(RERANKED)
        workplace.HousingAddress*Error: 직장 위치를 찾지 못함·서울 밖·겹치는 동 이름
        HousingDataUnavailableError: 시세나 금리가 비어 있음
    """
    if req.ranking_method != RankingMethod.WEIGHTED:
        # LLM 재정렬은 REQ-031에서 붙인다. 그 전에는 조용히 규칙 순위로 바꾸지 않고 알린다
        raise BadRequestError("LLM 재정렬(RERANKED)은 아직 지원하지 않습니다.")

    work = await workplace.find_workplace(conn, req.work_address)  # ①
    minutes = await commute.get_commute_minutes(conn, valkey, work.latitude, work.longitude)  # ②
    inputs = await repository.load_recommend_inputs(conn, minutes)  # ③
    rate = await repository.load_latest_rate(conn)
    if rate is None or inputs.price_period_end is None:
        raise HousingDataUnavailableError

    cond = Conditions(
        max_commute_minutes=req.max_commute_minutes,
        max_deposit_krw=req.max_deposit_krw,
        max_monthly_rent_krw=req.max_monthly_rent_krw,
        rent_types=req.rent_types,
        building_types=req.building_types or DEFAULT_BUILDING_TYPES,
        area_bands=req.area_bands or DEFAULT_AREA_BANDS,
        priorities=req.priorities,
    )
    ranking = rank_regions(inputs.candidates, cond, Fraction(rate.rate_pct))  # ④
    return build_result(req, work, inputs, rate, ranking)  # ⑤
