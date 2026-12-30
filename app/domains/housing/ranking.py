"""추천 순위 계산. (ai #41, 담당: 혜빈)

조건에 맞는 동을 거르고, 점수를 매겨 상위 5개를 고른다. DB·Valkey 없이 계산만 한다.
동별 시세·통근 시간·생활 지표는 부르는 쪽(service)이 넣어 준다.
규칙은 지역추천 설계서 5.1~5.6절을 따른다.

순서
1. 예산: 고른 주택 유형 × 면적 × 거래 유형 조합 중 하나라도 예산에 맞으면 통과 (5.1)
   - 전세: 보증금 중앙값 ≤ 보증금 상한
   - 월세: 보증금 중앙값 ≤ 보증금 상한 그리고 월세 중앙값 ≤ 월세 상한
2. 통근: 예상 통근 시간이 최대 통근을 넘거나, 갈 수 없는 동은 뺀다
3. 점수: 다섯 요소를 남은 후보 안 백분위(0~100)로 바꾼다. 같은 값은 같은 백분위(평균 순위) (5.2)
   - 비용은 월 환산 주거비 = 월세 + 보증금 × 정기예금 금리 ÷ 12. 순위에만 쓰고 화면에 보이지 않는다
   - 동의 비용은 거래 유형마다 대표 조합(5.5)을 고르고, 그중 더 낮은 값
4. 가중치: 순위합. 3개면 3:2:1, 2개면 2:1, 1개면 1. 고르지 않은 요소는 0 (5.3)
   - 아무것도 고르지 않으면 통근 → 비용
   - 고른 생활 요소(안전·편의시설·공원) 점수가 없는 후보가 있으면 그 요소는 빼고 다시 나눈다.
     뺀 요소는 missing_factors로 알려 준다 (12/24 혜빈 결정)
5. 총점 = Σ 백분위 × 가중치. 높은 순으로 5개.
   동점이면 1순위 → 2순위 → 3순위 요소 점수 → 법정동 코드 순 (5.4)
6. 카드에 붙일 값: 거래 유형별 대표 시세, 강점(고른 요소 중 백분위 50 이상, 높은 순 2개) (5.5),
   전세·월세 추천(전환율 vs 정기예금 금리, ±0.5%p) (6, ai #42)
7. 후보가 0개면 조건을 하나씩 풀어 보고 완화 제안을 최대 3개 만든다 (5.6)

점수와 가중치는 분수(Fraction)로 계산한다. 소수 오차로 동점이 갈리지 않게 하려는 것이다.
예: 1/3을 소수로 바꾸면 0.333…에서 잘려서, 수학적으로 같은 두 총점이 아주 조금 다르게 나올 수 있다.
분수는 1/3을 1/3 그대로 들고 있어서 같은 값은 정확히 같다.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from fractions import Fraction

from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType

TOP_N = 5  # 추천 개수 (REQ-029)
MAX_PRIORITIES = 3  # 우선순위는 최대 3개 (Tool 명세 4절)
MANWON = 10_000  # 시세는 만원 단위로 저장돼 있다. 예산(원)과 비교할 때 곱한다
MAX_STRENGTHS = 2  # 강점은 최대 2개 (설계서 5.5)
STRENGTH_MIN_PERCENTILE = 50  # 후보 안 백분위가 이 값 이상이어야 강점
MAX_RELAX_SUGGESTIONS = 3  # 완화 제안은 최대 3개 (설계서 5.6)


class HousingPriority(StrEnum):
    """선호 조건 5종. 사용자가 고른 순서가 우선순위다."""

    COMMUTE = "COMMUTE"  # 통근: 짧을수록 좋다
    COST = "COST"  # 비용: 월 환산 주거비가 낮을수록 좋다
    SAFETY = "SAFETY"  # 안전: 점수가 높을수록 좋다
    CONVENIENCE = "CONVENIENCE"  # 편의시설: 점수가 높을수록 좋다
    PARK = "PARK"  # 공원: 점수가 높을수록 좋다


# 아무것도 고르지 않았을 때. 직장·예산은 필수 입력이라 누구나 신경 쓰는 조건이다 (5.3)
DEFAULT_PRIORITIES = (HousingPriority.COMMUTE, HousingPriority.COST)
# 467개 동 기준 점수(region_dongs.factor_scores)에서 읽는 생활 요소
LIFE_FACTORS = (HousingPriority.SAFETY, HousingPriority.CONVENIENCE, HousingPriority.PARK)


# ---------- 입력·출력 모양 ----------
# dataclass: 값 여러 개를 이름 붙여 묶는 상자. frozen=True는 만든 뒤 값을 못 바꾸게 한다
# (계산 도중 실수로 원본 시세를 바꾸는 일을 막는다).


@dataclass(frozen=True)
class PriceRow:
    """동 하나의 주택 유형 × 면적 × 거래 유형 조합 시세 (market_price_stats 한 줄).

    동 거래가 5건 미만이면 구 추정값(level=GU)이 들어온다(설계서 4.1).
    예: (오피스텔, 20~40㎡, 전세, DONG, 266건, 보증금 24,000만원, 월세 0)
    """

    building_type: BuildingType
    area_band: AreaBand
    rent_type: RentType
    level: PriceLevel  # DONG(동 거래 5건 이상) 또는 GU(구 추정)
    sample_count: int  # 계산에 쓴 거래 수
    deposit_manwon: int  # 보증금 중앙값(만원)
    rent_manwon: int = 0  # 월세 중앙값(만원). 전세는 0
    # 25~75 백분위(만원). 구 추정(GU)일 때 카드에 "추정 범위"로 보여 준다 (REQ-027).
    # 순위에는 쓰지 않는다
    p25_deposit_manwon: int | None = None
    p75_deposit_manwon: int | None = None
    p25_rent_manwon: int | None = None
    p75_rent_manwon: int | None = None


@dataclass(frozen=True)
class Candidate:
    """추천 후보 동 하나. 거래 0건 동(is_active=false)은 부르는 쪽이 미리 뺀다 (설계서 3)."""

    bjd_code: str  # 법정동 코드 10자리
    prices: Sequence[PriceRow]  # 이 동의 모든 조합 시세
    commute_minutes: int | None  # 예상 통근 시간(분). 대중교통으로 갈 수 없으면 None
    factor_scores: dict[
        str, float
    ]  # 생활 지표 {"SAFETY": 72.5, ...}, 467개 동 기준 0~100. 없는 키도 있다


@dataclass(frozen=True)
class Conditions:
    """사용자 조건 (Tool 입력). 금액은 원."""

    max_commute_minutes: int
    max_deposit_krw: int
    max_monthly_rent_krw: int | None  # 월세를 고르지 않았으면 None
    rent_types: Sequence[RentType]  # 전세·월세 중 1개 이상
    building_types: Sequence[BuildingType]  # 고르지 않으면 부르는 쪽이 4종 전체를 넣는다
    area_bands: Sequence[AreaBand]  # 고르지 않으면 부르는 쪽이 [20㎡ 이하, 20~40㎡]를 넣는다
    priorities: Sequence[HousingPriority] = ()  # 고른 순서 = 우선순위. 비면 기본값


@dataclass(frozen=True)
class RentTypeAdvice:
    """전세·월세 추천 (설계서 6). 거래 유형을 하나만 골랐으면 모두 None."""

    recommended_type: RentType | None = None  # 비슷함·비교할 수 없음이면 None
    reason_code: str | None = None  # ONLY_JEONSE_FITS, MARKET_JEONSE, SIMILAR, ...
    conversion_rate_pct: Fraction | None = None  # 전환율(%). 실제로 비교했을 때만


@dataclass(frozen=True)
class RankedRegion:
    """추천 결과 동 하나."""

    rank: int  # 1~5
    bjd_code: str
    commute_minutes: int
    total_score: Fraction  # 총점 (내부용, Tool 결과·카드에 넣지 않는다)
    percentiles: dict[HousingPriority, Fraction]  # 고른 요소별 백분위 (내부용, 강점 고르기에 쓴다)
    fitting_prices: list[PriceRow]  # 예산을 통과한 조합
    representative_prices: list[PriceRow]  # 거래 유형마다 대표 조합 1개, 전세 → 월세 순 (5.5)
    strengths: list[HousingPriority]  # 강점 요소, 최대 2개 (5.5)
    type_advice: RentTypeAdvice  # 전세·월세 추천 (6)


@dataclass(frozen=True)
class RelaxSuggestion:
    """결과 없음일 때 조건 하나를 바꾸면 몇 곳이 나오는지 (설계서 5.6, Tool 명세 6.2).

    예: RelaxSuggestion("conditions.commute.maxMinutes", 50, 3) → "최대 통근 50분이면 3곳"
    value는 state 형식 그대로다. 목록은 추가한 뒤의 전체 목록, 금액은 원.
    제안 버튼은 path·value로 conditions.update payload를 만들어 보낸다(Agent 인터페이스 명세 3.2).
    """

    path: str  # 바꿀 state 경로
    value: int | list[str]
    region_count: int  # 이 값으로 바꾸면 통과하는 동 수 (1 이상)


@dataclass(frozen=True)
class RankingResult:
    candidate_count: int  # 예산·통근 필터를 통과한 동 수. 0이면 완화 제안을 한다
    priorities: list[HousingPriority]  # 실제 적용한 우선순위 (점수 없는 요소를 뺀 뒤)
    used_default_priorities: bool  # 기본값을 썼으면 assumptions에 남긴다
    weights: dict[HousingPriority, Fraction]  # 실제 가중치 (applied_weights)
    # 리스트 기본값은 field(default_factory=list)로 만든다.
    # 그냥 []로 두면 모든 결과가 리스트 하나를 같이 쓴다
    missing_factors: list[HousingPriority] = field(default_factory=list)  # 점수가 없어 뺀 요소
    regions: list[RankedRegion] = field(default_factory=list)
    relax_suggestions: list[RelaxSuggestion] = field(default_factory=list)  # 후보 0개일 때만


# ---------- 1. 예산 (설계서 5.1) ----------


def fits_budget(price: PriceRow, cond: Conditions) -> bool:
    """조합 하나가 예산 안인지. 상한과 같으면 통과(≤)."""
    # 보증금: 전세·월세 모두 확인한다. 만원 → 원으로 맞춰 비교
    if price.deposit_manwon * MANWON > cond.max_deposit_krw:
        return False
    if price.rent_type == RentType.MONTHLY:
        # 월세 상한이 없으면 월세 조합은 판단할 수 없다 (Tool 입력에서 월세를 고르면 상한이 필수)
        if cond.max_monthly_rent_krw is None:
            return False
        return price.rent_manwon * MANWON <= cond.max_monthly_rent_krw
    return True  # 전세는 보증금만 보면 된다


def fitting_prices(candidate: Candidate, cond: Conditions) -> list[PriceRow]:
    """사용자가 고른 조합 중 예산에 맞는 시세. 비어 있으면 그 동은 탈락이다.

    "하나라도 맞으면 통과"이므로 맞는 조합을 모두 모아 둔다.
    합친 중앙값 하나로 비교하지 않는 이유: 거래가 많은 비싼 유형(예: 오피스텔)이 값을 끌어올려
    싼 유형(예: 단독·다가구)이 있는 동까지 떨어뜨리기 때문이다.
    """
    return [
        p
        for p in candidate.prices
        if p.rent_type in cond.rent_types  # 고른 거래 유형인지
        and p.building_type in cond.building_types  # 고른 주택 유형인지
        and p.area_band in cond.area_bands  # 고른 면적인지
        and fits_budget(p, cond)  # 예산 안인지
    ]


def passes(candidate: Candidate, cond: Conditions) -> list[PriceRow] | None:
    """통근과 예산을 둘 다 통과하면 예산에 맞는 조합 목록, 아니면 None.

    통근을 먼저 본다. 갈 수 없거나(None) 최대 통근을 넘으면 예산은 볼 필요가 없다.
    순위 계산과 완화 제안(같은 필터를 조건만 바꿔 다시 센다)이 함께 쓴다.
    """
    minutes = candidate.commute_minutes
    if minutes is None or minutes > cond.max_commute_minutes:
        return None
    fits = fitting_prices(candidate, cond)
    return fits or None  # 맞는 조합이 하나도 없으면(빈 목록) 탈락


def count_passing(candidates: Sequence[Candidate], cond: Conditions) -> int:
    """조건을 통과하는 동 수."""
    return sum(1 for c in candidates if passes(c, cond) is not None)


# ---------- 3. 점수 (설계서 5.2) ----------


def monthly_cost_krw(price: PriceRow, base_rate_pct: Fraction) -> Fraction:
    """월 환산 주거비(원) = 월세 + 보증금 × 금리 ÷ 12.

    전세와 월세를 같은 단위(원/월)로 비교하려고 쓴다. 보증금을 은행에 넣었으면 받았을 이자를
    "보증금의 한 달 비용"으로 본다. 예 (금리 3.56%): 전세 1억 → 월 약 29.7만원.
    """
    deposit = price.deposit_manwon * MANWON
    rent = price.rent_manwon * MANWON
    # 금리는 %라서 100으로 나누고, 1년 이자를 12로 나눠 한 달 값으로 만든다
    return rent + deposit * base_rate_pct / 100 / 12


def representative(prices: Sequence[PriceRow], base_rate_pct: Fraction) -> PriceRow:
    """대표 조합 (설계서 5.5): 동 시세 우선 → 거래 수 많은 것 → 더 싼 것.

    가장 싼 조합을 고르지 않는 이유: 거래가 몇 건 안 되는 특이한 값이 대표가 될 수 있다.

    min(key=...)는 key 값이 가장 작은 것을 고른다. key가 (a, b, c)처럼 여러 개면 a부터 비교하고,
    같을 때만 b, c로 넘어간다.
    - a: DONG이면 False(0), GU면 True(1) → 동 시세가 먼저
    - b: 거래 수에 -를 붙여서 많을수록 작아지게 → 거래 수 많은 것이 먼저
    - c: 월 환산 주거비 → 싼 것이 먼저
    """
    return min(
        prices,
        key=lambda p: (
            p.level != PriceLevel.DONG,
            -p.sample_count,
            monthly_cost_krw(p, base_rate_pct),
        ),
    )


def representatives_by_rent_type(
    prices: Sequence[PriceRow], base_rate_pct: Fraction
) -> list[PriceRow]:
    """거래 유형마다 대표 조합 1개 (전세 → 월세 순). 예산을 통과한 조합이 없는 유형은 빠진다.

    거래 유형을 하나만 골랐으면 그 유형 하나만 나온다(Tool 명세 6.1 market_prices).
    전세·월세가 둘 다 통과한 같은 유형·면적 조합이 있으면 그 조합을 쓴다(설계서 6).
    카드에서 전세·월세를 같은 집 기준으로 나란히 보고, 전환율도 이 두 줄로 계산한다.
    """
    pair = matching_pair(prices, base_rate_pct)
    if pair is not None:
        return list(pair)
    return representatives_per_rent_type(prices, base_rate_pct)


def representatives_per_rent_type(
    prices: Sequence[PriceRow], base_rate_pct: Fraction
) -> list[PriceRow]:
    """거래 유형마다 따로 고른 대표 조합 (전세 → 월세 순). 순위의 비용 점수에 쓴다.

    같은 조합으로 맞추지 않는다. 비용 점수는 "이 동네에 보통 얼마 드나"를 보는 값이라,
    유형마다 거래가 가장 많은 조합이 실제에 가깝다 (12/27 혜빈 결정, ai #42).
    """
    result = []
    for rent_type in RentType:  # 전세, 월세 순서로
        rows = [p for p in prices if p.rent_type == rent_type]
        if rows:  # 그 거래 유형에 예산을 통과한 조합이 있을 때만
            result.append(representative(rows, base_rate_pct))
    return result


def dong_cost_krw(prices: Sequence[PriceRow], base_rate_pct: Fraction) -> Fraction:
    """동의 비용 값. 거래 유형마다 대표 조합을 고르고 더 낮은 월 환산 주거비를 쓴다.

    전세·월세를 둘 다 골랐고 둘 다 예산에 맞으면, 사용자에게 더 유리한 쪽으로 비교한다.
    카드 시세는 전월세 비교를 위해 같은 조합으로 맞출 수 있지만(설계서 6),
    비용 점수는 유형마다 따로 고른 대표 조합으로 계산한다. 비용 점수는 화면에 보이지 않는다.
    """
    reps = representatives_per_rent_type(prices, base_rate_pct)
    return min(monthly_cost_krw(p, base_rate_pct) for p in reps)


def percentiles(values: dict[str, float | Fraction], higher_is_better: bool) -> dict[str, Fraction]:
    """후보 안 백분위(0~100). 가장 좋은 동이 100, 가장 나쁜 동이 0.

    왜 백분위로 바꾸나: 통근(분)·비용(원)·안전(점수)은 단위와 퍼진 정도가 달라서 그대로 더하면
    큰 숫자(원)가 다 이긴다. 모두 "후보 중 몇 등쯤인가"로 바꿔야 가중치가 정한 대로 작동한다.

    계산: 나쁜 값부터 1, 2, …, n등을 매기고 (등수 - 1) ÷ (n - 1) × 100.
    같은 값은 차지한 등수의 평균을 같이 받는다.
    예 (통근, 짧을수록 좋음): {A: 10분, B: 20분, C: 20분, D: 40분}
      나쁜 순 정렬: 40(D) 20(B) 20(C) 10(A) → D 1등, B·C 2·3등의 평균 2.5등, A 4등
      → D 0, B·C (2.5-1)/3×100 = 50, A 100
    후보가 1개면 비교할 상대가 없으니 100이다.
    """
    n = len(values)
    if n == 1:
        return {code: Fraction(100) for code in values}
    # 나쁜 값이 앞에 오게 정렬한다.
    # 높을수록 좋으면 오름차순(작은 값이 나쁨), 낮을수록 좋으면 내림차순(큰 값이 나쁨)
    ordered = sorted(values.values(), reverse=not higher_is_better)
    # 값마다 처음 나온 등수와 마지막 등수를 기록한다 (같은 값이 여러 개면 둘이 다르다)
    first_rank: dict[float | Fraction, int] = {}
    last_rank: dict[float | Fraction, int] = {}
    for i, v in enumerate(ordered, start=1):
        first_rank.setdefault(v, i)  # 처음 본 값만 기록
        last_rank[v] = i  # 볼 때마다 덮어써서 마지막 등수가 남는다
    result = {}
    for code, v in values.items():
        avg_rank = Fraction(first_rank[v] + last_rank[v], 2)  # 같은 값들의 평균 등수
        result[code] = (avg_rank - 1) / (n - 1) * 100
    return result


# ---------- 4. 가중치 (설계서 5.3) ----------


def resolve_priorities(
    priorities: Sequence[HousingPriority],
) -> tuple[list[HousingPriority], bool]:
    """실제 적용할 우선순위와 기본값을 썼는지를 돌려준다."""
    if not priorities:
        return list(DEFAULT_PRIORITIES), True
    # 아래 두 경우는 Tool 입력 검증(Pydantic)에서 먼저 막는다. 여기서는 한 번 더 확인만 한다
    if len(priorities) > MAX_PRIORITIES:
        raise ValueError(f"우선순위는 최대 {MAX_PRIORITIES}개입니다.")
    if len(set(priorities)) != len(priorities):
        raise ValueError("같은 우선순위를 두 번 고를 수 없습니다.")
    return list(priorities), False


def rank_sum_weights(priorities: Sequence[HousingPriority]) -> dict[HousingPriority, Fraction]:
    """순위합(Rank Sum) 가중치.

    n개를 골랐으면 1순위부터 n, n-1, …, 1점을 주고 합으로 나눈다.
    - 3개: 3/6, 2/6, 1/6 = 50%, 33%, 17%
    - 2개: 2/3, 1/3 = 67%, 33%
    - 1개: 1 = 100%
    고르지 않은 요소는 여기에 없으므로 가중치 0이다.
    """
    n = len(priorities)
    total = n * (n + 1) // 2  # 1 + 2 + … + n
    # enumerate는 (0, 1순위), (1, 2순위), … 를 준다. 1순위(i=0)가 n점
    return {p: Fraction(n - i, total) for i, p in enumerate(priorities)}


def find_missing_factors(
    priorities: Sequence[HousingPriority], candidates: Sequence[Candidate]
) -> list[HousingPriority]:
    """고른 생활 요소 중 후보 하나라도 점수가 없는 것.

    점수가 없는 동이 섞이면 그 요소로는 후보를 공정하게 비교할 수 없어서, 요소를 통째로 뺀다.
    (점수 없는 동만 50점으로 채우면 실제보다 좋거나 나쁘게 보일 수 있다)
    통근·비용은 필터를 통과한 동이면 항상 값이 있어서 확인하지 않는다.
    지금 데이터는 467개 동 모두 점수가 있어서, 데이터 갱신이 잘못됐을 때를 위한 대비다.
    """
    return [
        p
        for p in priorities
        if p in LIFE_FACTORS and any(c.factor_scores.get(p.value) is None for c in candidates)
    ]


# ---------- 6. 강점 (설계서 5.5) ----------


def pick_strengths(
    priorities: Sequence[HousingPriority], scores: dict[HousingPriority, Fraction]
) -> list[HousingPriority]:
    """고른 요소 중 백분위 50 이상을 높은 순으로 최대 2개.

    순위를 매긴 요소와 같은 요소로 이유를 보여 줘야 "왜 이 동이 1등인지"가 맞아떨어진다.
    점수가 같으면 우선순위가 높은 요소가 먼저다 (sorted는 같은 값의 원래 순서를 지킨다).
    """
    good = [p for p in priorities if scores[p] >= STRENGTH_MIN_PERCENTILE]
    return sorted(good, key=lambda p: -scores[p])[:MAX_STRENGTHS]


# ---------- 7. 결과 없음 완화 제안 (설계서 5.6) ----------

COMMUTE_STEP_MIN = 10  # 최대 통근 한 단계 +10분
COMMUTE_LIMIT_MIN = 120  # 최대 120분 (Tool 입력 범위와 같다)
RENT_STEP_KRW = 50_000  # 월세 상한 한 단계 +5만원
DEPOSIT_STEP_KRW = 10_000_000  # 보증금 상한 한 단계 +1,000만원
BUDGET_LIMIT_RATIO = Fraction(3, 2)  # 금액은 원래 상한의 +50%까지

PATH_COMMUTE = "conditions.commute.maxMinutes"
PATH_AREA = "conditions.housing.areaBands"
PATH_BUILDING = "conditions.housing.buildingTypes"
PATH_RENT = "conditions.budget.monthlyRentMaxKrw"
PATH_DEPOSIT = "conditions.budget.depositMaxKrw"


def _replace(cond: Conditions, **changes) -> Conditions:
    """조건 하나만 바꾼 복사본. frozen이라 원본은 그대로 둔다."""
    return replace(cond, **changes)


def _first_amount_that_works(
    candidates: Sequence[Candidate],
    cond: Conditions,
    field_name: str,
    start: int,
    step: int,
    limit: int | Fraction,
) -> tuple[int, int] | None:
    """start + step부터 한 단계씩 올려 처음으로 1곳 이상 나오는 (값, 동 수). 끝까지 0곳이면 None."""
    value = start + step
    while value <= limit:
        count = count_passing(candidates, _replace(cond, **{field_name: value}))
        if count > 0:
            return value, count  # 처음으로 나오는 값에서 멈춘다
        value += step
    return None


def _neighbor_area_bands(chosen: Sequence[AreaBand]) -> list[AreaBand]:
    """고른 면적 구간 바로 옆의 고르지 않은 구간. 예: [20㎡ 이하, 20~40㎡] → [40~60㎡]."""
    order = list(AreaBand)  # UNDER_20, A20_40, A40_60, OVER_60 (작은 것부터)
    result = []
    for i, band in enumerate(order):
        if band in chosen:
            continue
        left = order[i - 1] if i > 0 else None
        right = order[i + 1] if i + 1 < len(order) else None
        if left in chosen or right in chosen:
            result.append(band)
    return result


def relax_suggestions(candidates: Sequence[Candidate], cond: Conditions) -> list[RelaxSuggestion]:
    """조건을 하나씩만 풀어 보고, 처음으로 1곳 이상 나오는 값을 제안한다. 최대 3개.

    순서: 통근 → 면적 → 주택 유형 → 월세 → 보증금. 예산은 가장 바꾸기 어려워 뒤에 둔다.
    거래 유형(전세·월세)은 바꾸지 않는다(REQ-029).
    끝까지 풀어도 0곳인 조건은 제안하지 않는다.
    """
    found: list[RelaxSuggestion] = []

    # 1) 최대 통근: +10분씩, 120분까지
    hit = _first_amount_that_works(
        candidates,
        cond,
        "max_commute_minutes",
        cond.max_commute_minutes,
        COMMUTE_STEP_MIN,
        COMMUTE_LIMIT_MIN,
    )
    if hit:
        found.append(RelaxSuggestion(PATH_COMMUTE, hit[0], hit[1]))

    # 2) 면적: 바로 옆 구간 1개 추가. 옆 구간이 둘이면 더 많이 나오는 쪽, 같으면 작은 면적 쪽
    best_area: tuple[int, list[AreaBand]] | None = None
    for band in _neighbor_area_bands(cond.area_bands):
        bands = [b for b in AreaBand if b in cond.area_bands or b == band]  # 작은 것부터 정렬
        count = count_passing(candidates, _replace(cond, area_bands=bands))
        if count > 0 and (best_area is None or count > best_area[0]):
            best_area = (count, bands)
    if best_area:
        found.append(RelaxSuggestion(PATH_AREA, [b.value for b in best_area[1]], best_area[0]))

    # 3) 주택 유형: 고르지 않은 유형을 모두 추가 (이미 4종이면 건너뛴다)
    if len(set(cond.building_types)) < len(BuildingType):
        all_types = list(BuildingType)
        count = count_passing(candidates, _replace(cond, building_types=all_types))
        if count > 0:
            found.append(RelaxSuggestion(PATH_BUILDING, [t.value for t in all_types], count))

    # 4) 월세 상한: 월세를 골랐을 때만. +5만원씩, 원래 상한의 1.5배까지
    rent = cond.max_monthly_rent_krw
    if RentType.MONTHLY in cond.rent_types and rent is not None:
        hit = _first_amount_that_works(
            candidates,
            cond,
            "max_monthly_rent_krw",
            rent,
            RENT_STEP_KRW,
            rent * BUDGET_LIMIT_RATIO,
        )
        if hit:
            found.append(RelaxSuggestion(PATH_RENT, hit[0], hit[1]))

    # 5) 보증금 상한: +1,000만원씩, 원래 상한의 1.5배까지
    hit = _first_amount_that_works(
        candidates,
        cond,
        "max_deposit_krw",
        cond.max_deposit_krw,
        DEPOSIT_STEP_KRW,
        cond.max_deposit_krw * BUDGET_LIMIT_RATIO,
    )
    if hit:
        found.append(RelaxSuggestion(PATH_DEPOSIT, hit[0], hit[1]))

    return found[:MAX_RELAX_SUGGESTIONS]  # 앞 순서부터 3개


# ---------- 6. 전세·월세 추천 (설계서 6, ai #42) ----------

# 전환율과 금리 차이가 이 값 이하면 "비슷함" (±0.5%p, 경계 포함)
ADVICE_MARGIN_PCT = Fraction(1, 2)


def matching_pair(
    prices: Sequence[PriceRow], base_rate_pct: Fraction
) -> tuple[PriceRow, PriceRow] | None:
    """전세·월세가 둘 다 예산을 통과한 같은 주택 유형·면적 조합 (전세 줄, 월세 줄).

    여러 개면 대표 조합과 같은 순서로 하나를 고른다 (설계서 6 → 5.5).
    - a: 구 추정(GU) 줄이 적은 것 → 동 시세 우선
    - b: 두 줄 거래 수 합이 많은 것
    - c: 둘 중 더 낮은 월 환산 주거비가 싼 것
    없으면 None.
    """
    jeonse_rows = {
        (p.building_type, p.area_band): p for p in prices if p.rent_type == RentType.JEONSE
    }
    pairs = [
        (jeonse_rows[(p.building_type, p.area_band)], p)
        for p in prices
        if p.rent_type == RentType.MONTHLY and (p.building_type, p.area_band) in jeonse_rows
    ]
    if not pairs:
        return None
    return min(
        pairs,
        key=lambda pair: (
            sum(p.level != PriceLevel.DONG for p in pair),
            -(pair[0].sample_count + pair[1].sample_count),
            min(monthly_cost_krw(p, base_rate_pct) for p in pair),
        ),
    )


def conversion_rate_pct(jeonse: PriceRow, monthly: PriceRow) -> Fraction | None:
    """전환율(%) = 월세 × 12 ÷ (전세 보증금 − 월세 보증금) × 100.

    보증금 차이만큼을 월세로 냈을 때 1년에 몇 %를 내는 셈인지 본다.
    예: 전세 1억 4,500만, 월세 1,000만/55만 → 660만 ÷ 1억 3,500만 = 4.89%.
    월세 보증금이 전세 보증금 이상이면 나눌 값이 0 이하라 계산하지 않는다(None).
    만원 단위끼리 나누므로 원으로 바꾸지 않아도 같다.
    """
    gap = jeonse.deposit_manwon - monthly.deposit_manwon
    if gap <= 0:
        return None
    return Fraction(monthly.rent_manwon * 12 * 100, gap)


def advise_rent_type(
    prices: Sequence[PriceRow],
    rent_types: Sequence[RentType],
    base_rate_pct: Fraction,
) -> RentTypeAdvice:
    """전세·월세 중 어느 쪽이 유리한지 (설계서 6). 대출은 생각하지 않는다 (D-27).

    prices: 이 동에서 예산을 통과한 조합
    - 거래 유형을 하나만 골랐으면 비교하지 않는다 (모두 None)
    - 한쪽만 예산에 맞으면 그쪽 (ONLY_JEONSE_FITS / ONLY_MONTHLY_FITS)
    - 둘 다 맞으면 같은 유형·면적 조합의 전환율을 금리와 비교한다
      전환율이 금리보다 0.5%p 넘게 높음 → 월세가 비싼 편 → 전세 유리 (MARKET_JEONSE)
      0.5%p 넘게 낮음 → 월세 유리 (MARKET_MONTHLY), 그 사이(경계 포함) → 비슷함 (SIMILAR)
    - 같은 조합이 없거나 계산할 수 없으면 NOT_COMPARABLE
    """
    if set(rent_types) != {RentType.JEONSE, RentType.MONTHLY}:
        return RentTypeAdvice()
    has_jeonse = any(p.rent_type == RentType.JEONSE for p in prices)
    has_monthly = any(p.rent_type == RentType.MONTHLY for p in prices)
    if not has_monthly:
        return RentTypeAdvice(RentType.JEONSE, "ONLY_JEONSE_FITS")
    if not has_jeonse:
        return RentTypeAdvice(RentType.MONTHLY, "ONLY_MONTHLY_FITS")

    pair = matching_pair(prices, base_rate_pct)
    rate = conversion_rate_pct(*pair) if pair is not None else None
    if rate is None:
        return RentTypeAdvice(None, "NOT_COMPARABLE")
    gap = rate - base_rate_pct
    if gap > ADVICE_MARGIN_PCT:
        return RentTypeAdvice(RentType.JEONSE, "MARKET_JEONSE", rate)
    if gap < -ADVICE_MARGIN_PCT:
        return RentTypeAdvice(RentType.MONTHLY, "MARKET_MONTHLY", rate)
    return RentTypeAdvice(None, "SIMILAR", rate)


# ---------- 전체 흐름 ----------


def rank_regions(
    candidates: Sequence[Candidate],
    cond: Conditions,
    base_rate_pct: Fraction,
) -> RankingResult:
    """예산·통근으로 거르고 점수를 매겨 상위 5개를 고른다. 0개면 완화 제안을 만든다.

    candidates: 추천 대상 동 전부 (거래 0건 동은 뺀 상태). 완화 제안이 다시 세어 보려면
        통근·예산을 통과하지 못한 동도 들어 있어야 한다.
    base_rate_pct: 정기예금 금리(%). base_rates의 최신 월 값 (월 환산 주거비에 쓴다)
    """
    chosen, used_default = resolve_priorities(cond.priorities)

    # 1·2. 예산과 통근으로 거르기
    # passed = {동 코드: (동, 예산을 통과한 조합들)}
    passed: dict[str, tuple[Candidate, list[PriceRow]]] = {}
    for c in candidates:
        fits = passes(c, cond)
        if fits is not None:
            passed[c.bjd_code] = (c, fits)

    # 4. 점수 없는 생활 요소를 빼고 가중치를 정한다.
    # 고른 요소가 모두 빠지면 기본 우선순위(통근 → 비용)로 돌아간다. 통근·비용은 항상 값이 있다
    missing = find_missing_factors(chosen, [c for c, _ in passed.values()])
    priorities = [p for p in chosen if p not in missing]
    if not priorities:
        priorities, used_default = list(DEFAULT_PRIORITIES), True
    weights = rank_sum_weights(priorities)

    result = RankingResult(
        candidate_count=len(passed),
        priorities=priorities,
        used_default_priorities=used_default,
        weights=weights,
        missing_factors=missing,
    )
    if not passed:
        # 7. 후보 0개: 조건을 풀어 보고 제안한다
        result.relax_suggestions.extend(relax_suggestions(candidates, cond))
        return result

    # 3. 고른 요소만 백분위로 바꾼다 (고르지 않은 요소는 가중치가 0이라 계산하지 않는다)
    # scores = {요소: {동 코드: 백분위}}
    scores: dict[HousingPriority, dict[str, Fraction]] = {}
    for p in priorities:
        if p == HousingPriority.COMMUTE:
            raw = {code: c.commute_minutes for code, (c, _) in passed.items()}
            scores[p] = percentiles(raw, higher_is_better=False)  # 짧을수록 좋다
        elif p == HousingPriority.COST:
            raw = {code: dong_cost_krw(fits, base_rate_pct) for code, (_, fits) in passed.items()}
            scores[p] = percentiles(raw, higher_is_better=False)  # 쌀수록 좋다
        else:
            # 안전·편의시설·공원은 467개 동 기준 점수를 그대로 두고, 후보끼리 등수만 다시 매긴다.
            # 점수가 없는 요소는 위에서 뺐으므로 여기서는 항상 값이 있다
            raw = {code: c.factor_scores[p.value] for code, (c, _) in passed.items()}
            scores[p] = percentiles(raw, higher_is_better=True)  # 높을수록 좋다

    def total_score(code: str) -> Fraction:
        """총점 = Σ 요소 백분위 × 가중치."""
        return sum((scores[p][code] * weights[p] for p in priorities), Fraction(0))

    # 5. 정렬. sorted는 작은 값부터 놓으므로 "높을수록 앞"인 값에는 -를 붙인다
    # 비교 순서: 총점 → 1순위 점수 → 2순위 → 3순위 → 동 코드(같은 입력이면 항상 같은 결과)
    def sort_key(code: str) -> tuple:
        by_priority = tuple(-scores[p][code] for p in priorities)
        return (-total_score(code), *by_priority, code)

    top = sorted(passed, key=sort_key)[:TOP_N]  # 앞에서 5개

    # 6. 카드에 붙일 값
    for rank, code in enumerate(top, start=1):
        c, fits = passed[code]
        region_scores = {p: scores[p][code] for p in priorities}
        result.regions.append(
            RankedRegion(
                rank=rank,
                bjd_code=code,
                commute_minutes=c.commute_minutes,
                total_score=total_score(code),
                percentiles=region_scores,
                fitting_prices=fits,
                representative_prices=representatives_by_rent_type(fits, base_rate_pct),
                strengths=pick_strengths(priorities, region_scores),
                type_advice=advise_rent_type(fits, cond.rent_types, base_rate_pct),
            )
        )
    return result
