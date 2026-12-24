"""추천 순위 계산. (ai #41, 담당: 혜빈)

조건에 맞는 동을 거르고, 점수를 매겨 상위 5개를 고른다. DB·Valkey 없이 계산만 한다.
동별 시세·통근 시간·생활 지표는 부르는 쪽이 넣어 준다(진짜 데이터 연결은 service).
규칙은 지역추천 설계서 5.1~5.4절을 따른다.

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
5. 총점 = Σ 백분위 × 가중치. 높은 순으로 5개.
   동점이면 1순위 → 2순위 → 3순위 요소 점수 → 법정동 코드 순 (5.4)

점수와 가중치는 분수(Fraction)로 계산한다. 소수 오차로 동점이 갈리지 않게 하려는 것이다.
예: 1/3을 소수로 바꾸면 0.333…에서 잘려서, 수학적으로 같은 두 총점이 아주 조금 다르게 나올 수 있다.
분수는 1/3을 1/3 그대로 들고 있어서 같은 값은 정확히 같다.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction

from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType

TOP_N = 5  # 추천 개수 (REQ-029)
MAX_PRIORITIES = 3  # 우선순위는 최대 3개 (Tool 명세 4절)
MANWON = 10_000  # 시세는 만원 단위로 저장돼 있다. 예산(원)과 비교할 때 곱한다


class HousingPriority(StrEnum):
    """선호 조건 5종. 사용자가 고른 순서가 우선순위다."""

    COMMUTE = "COMMUTE"  # 통근: 짧을수록 좋다
    COST = "COST"  # 비용: 월 환산 주거비가 낮을수록 좋다
    SAFETY = "SAFETY"  # 안전: 점수가 높을수록 좋다
    CONVENIENCE = "CONVENIENCE"  # 편의시설: 점수가 높을수록 좋다
    PARK = "PARK"  # 공원: 점수가 높을수록 좋다


# 아무것도 고르지 않았을 때. 직장·예산은 필수 입력이라 누구나 신경 쓰는 조건이다 (5.3)
DEFAULT_PRIORITIES = (HousingPriority.COMMUTE, HousingPriority.COST)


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


@dataclass(frozen=True)
class Candidate:
    """추천 후보 동 하나. 거래 0건 동(is_active=false)은 부르는 쪽이 미리 뺀다 (설계서 3)."""

    bjd_code: str  # 법정동 코드 10자리
    prices: Sequence[PriceRow]  # 이 동의 모든 조합 시세
    commute_minutes: int | None  # 예상 통근 시간(분). 대중교통으로 갈 수 없으면 None
    factor_scores: dict[str, float]  # 생활 지표 {"SAFETY": 72.5, ...}, 467개 동 기준 0~100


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
class RankedRegion:
    """추천 결과 동 하나."""

    rank: int  # 1~5
    bjd_code: str
    commute_minutes: int
    total_score: Fraction  # 총점 (내부용, 카드에 넣지 않는다)
    percentiles: dict[HousingPriority, Fraction]  # 고른 요소별 백분위 (내부용, 강점 고르기에 쓴다)
    fitting_prices: list[PriceRow]  # 예산을 통과한 조합 (대표 시세·전세·월세 추천에 쓴다)


@dataclass(frozen=True)
class RankingResult:
    candidate_count: int  # 예산·통근 필터를 통과한 동 수. 0이면 완화 제안을 한다
    priorities: list[HousingPriority]  # 실제 적용한 우선순위
    used_default_priorities: bool  # 기본값을 썼으면 assumptions에 남긴다
    weights: dict[HousingPriority, Fraction]  # 실제 가중치 (applied_weights)
    # 리스트 기본값은 field(default_factory=list)로 만든다.
    # 그냥 []로 두면 모든 결과가 리스트 하나를 같이 쓴다
    regions: list[RankedRegion] = field(default_factory=list)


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


def dong_cost_krw(prices: Sequence[PriceRow], base_rate_pct: Fraction) -> Fraction:
    """동의 비용 값. 거래 유형마다 대표 조합을 고르고 더 낮은 월 환산 주거비를 쓴다.

    전세·월세를 둘 다 골랐고 둘 다 예산에 맞으면, 사용자에게 더 유리한 쪽으로 비교한다.
    TODO(#42): 같은 유형·면적 조합끼리 비교하는 규칙(설계서 6)이 붙으면 대표 조합이 바뀔 수 있다.
    """
    costs = []
    for rent_type in RentType:  # 전세, 월세 순서로
        rows = [p for p in prices if p.rent_type == rent_type]
        if rows:  # 그 거래 유형에 예산을 통과한 조합이 있을 때만
            costs.append(monthly_cost_krw(representative(rows, base_rate_pct), base_rate_pct))
    return min(costs)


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


# ---------- 전체 흐름 ----------


def rank_regions(
    candidates: Sequence[Candidate],
    cond: Conditions,
    base_rate_pct: Fraction,
) -> RankingResult:
    """예산·통근으로 거르고 점수를 매겨 상위 5개를 고른다.

    base_rate_pct: 정기예금 금리(%). base_rates의 최신 월 값 (월 환산 주거비에 쓴다)
    """
    priorities, used_default = resolve_priorities(cond.priorities)
    weights = rank_sum_weights(priorities)

    # 1·2. 예산과 통근으로 거르기
    # passed = {동 코드: (동, 예산을 통과한 조합들)}
    passed: dict[str, tuple[Candidate, list[PriceRow]]] = {}
    for c in candidates:
        # 통근을 먼저 본다. 갈 수 없거나(None) 최대 통근을 넘으면 예산은 볼 필요가 없다
        if c.commute_minutes is None or c.commute_minutes > cond.max_commute_minutes:
            continue
        fits = fitting_prices(c, cond)
        if fits:  # 맞는 조합이 하나라도 있으면 통과
            passed[c.bjd_code] = (c, fits)

    result = RankingResult(
        candidate_count=len(passed),
        priorities=priorities,
        used_default_priorities=used_default,
        weights=weights,
    )
    if not passed:
        return result  # 후보 0개. 부르는 쪽이 완화 제안(설계서 5.6)을 계산한다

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
            # 안전·편의시설·공원은 467개 동 기준 점수를 그대로 두고, 후보끼리 등수만 다시 매긴다
            # TODO(#41 마무리): 점수가 없는 동 처리 (missing_factors). 지금은 KeyError가 난다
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
    for rank, code in enumerate(top, start=1):
        c, fits = passed[code]
        result.regions.append(
            RankedRegion(
                rank=rank,
                bjd_code=code,
                commute_minutes=c.commute_minutes,
                total_score=total_score(code),
                percentiles={p: scores[p][code] for p in priorities},
                fitting_prices=fits,
            )
        )
    return result
