"""추천 순위 계산 테스트. 실제 시세 대신 작은 가짜 동네로 검증한다. (설계서 5.1~5.4)"""

from fractions import Fraction

import pytest

from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType
from app.domains.housing.ranking import (
    Candidate,
    Conditions,
    HousingPriority,
    PriceRow,
    dong_cost_krw,
    fits_budget,
    fitting_prices,
    monthly_cost_krw,
    percentiles,
    rank_regions,
    rank_sum_weights,
    representative,
    resolve_priorities,
)

APT, OFFICETEL, DETACHED = BuildingType.APT, BuildingType.OFFICETEL, BuildingType.DETACHED
U20, A20_40, A40_60 = AreaBand.UNDER_20, AreaBand.A20_40, AreaBand.A40_60
JEONSE, MONTHLY = RentType.JEONSE, RentType.MONTHLY
DONG, GU = PriceLevel.DONG, PriceLevel.GU
COMMUTE, COST = HousingPriority.COMMUTE, HousingPriority.COST
SAFETY, CONVENIENCE, PARK = (
    HousingPriority.SAFETY,
    HousingPriority.CONVENIENCE,
    HousingPriority.PARK,
)
RATE = Fraction("3.6")  # 정기예금 금리(%)


def jeonse(deposit, building=OFFICETEL, area=A20_40, level=DONG, count=10):
    return PriceRow(building, area, JEONSE, level, count, deposit)


def monthly(deposit, rent, building=OFFICETEL, area=A20_40, level=DONG, count=10):
    return PriceRow(building, area, MONTHLY, level, count, deposit, rent)


def dong(code, prices, commute=30, safety=50.0, convenience=50.0, park=50.0):
    return Candidate(
        code,
        prices,
        commute,
        {"SAFETY": safety, "CONVENIENCE": convenience, "PARK": park},
    )


def cond(
    deposit_krw=100_000_000,
    rent_krw=None,
    max_commute=60,
    rent_types=(JEONSE,),
    buildings=(APT, OFFICETEL, DETACHED, BuildingType.ROW_HOUSE),
    areas=(U20, A20_40),
    priorities=(),
):
    return Conditions(max_commute, deposit_krw, rent_krw, rent_types, buildings, areas, priorities)


# ---------- 1. 예산 ----------


def test_jeonse_fits_when_deposit_is_at_or_below_limit():
    c = cond(deposit_krw=100_000_000)
    assert fits_budget(jeonse(10_000), c)  # 1억 = 상한 (경계 포함)
    assert not fits_budget(jeonse(10_001), c)


def test_monthly_needs_both_deposit_and_rent_within_limits():
    c = cond(deposit_krw=10_000_000, rent_krw=500_000, rent_types=(MONTHLY,))
    assert fits_budget(monthly(1_000, 50), c)
    assert not fits_budget(monthly(1_000, 51), c)  # 월세 초과
    assert not fits_budget(monthly(1_001, 50), c)  # 보증금 초과


def test_monthly_without_rent_limit_does_not_fit():
    assert not fits_budget(monthly(1_000, 50), cond(rent_types=(MONTHLY,)))


def test_dong_passes_when_any_chosen_combination_fits():
    """설계서 5.1 청량리동 예: 합친 중앙값은 넘어도 싼 조합 하나가 맞으면 통과."""
    prices = [
        jeonse(24_000, building=OFFICETEL, count=266),
        jeonse(7_500, building=DETACHED, area=U20, count=20),
    ]
    fits = fitting_prices(dong("A", prices), cond(deposit_krw=100_000_000))
    assert fits == [prices[1]]


def test_unchosen_combinations_are_ignored():
    prices = [
        jeonse(5_000, area=A40_60),  # 면적을 고르지 않음
        jeonse(5_000, building=APT),  # 유형을 고르지 않음
        monthly(500, 30),  # 거래 유형을 고르지 않음
    ]
    c = cond(buildings=(OFFICETEL,), areas=(A20_40,), rent_types=(JEONSE,))
    assert fitting_prices(dong("A", prices), c) == []


# ---------- 3. 점수 ----------


def test_monthly_cost_adds_deposit_interest_to_rent():
    """설계서 5.2 예: 금리 3.56%에 전세 1억은 월 약 29.7만원."""
    rate = Fraction("3.56")
    assert monthly_cost_krw(jeonse(10_000), rate) == Fraction(100_000_000 * 356, 100 * 100 * 12)
    assert round(monthly_cost_krw(jeonse(10_000), rate)) == 296_667
    # 월세 1,000만원/50만원 → 50만 + 1,000만 × 3.56% ÷ 12 ≈ 53만
    assert round(monthly_cost_krw(monthly(1_000, 50), rate)) == 529_667


def test_representative_prefers_dong_price_then_count_then_cheaper():
    gu = jeonse(5_000, level=GU, count=100)
    few = jeonse(6_000, count=5)
    many = jeonse(9_000, count=50)
    many_cheaper = jeonse(8_000, count=50)
    assert representative([gu, few], RATE) == few  # 동 시세 우선
    assert representative([few, many], RATE) == many  # 거래 수 많은 것
    assert representative([many, many_cheaper], RATE) == many_cheaper  # 같으면 더 싼 것


def test_dong_cost_uses_lower_of_jeonse_and_monthly_representatives():
    j = jeonse(10_000)  # 월 30만
    m = monthly(1_000, 20)  # 월 23만
    assert dong_cost_krw([j, m], RATE) == monthly_cost_krw(m, RATE)


def test_percentiles_best_is_100_worst_is_0_and_ties_share_average_rank():
    # 통근(낮을수록 좋음): 10분이 100, 40분이 0, 20분 둘은 2·3위 평균
    result = percentiles({"A": 10, "B": 20, "C": 20, "D": 40}, higher_is_better=False)
    assert result == {"A": 100, "B": 50, "C": 50, "D": 0}


def test_percentiles_higher_is_better():
    result = percentiles({"A": 90.0, "B": 10.0, "C": 50.0}, higher_is_better=True)
    assert result == {"A": 100, "B": 0, "C": 50}


def test_single_candidate_gets_100():
    assert percentiles({"A": 30}, higher_is_better=False) == {"A": 100}


# ---------- 4. 가중치 ----------


def test_rank_sum_weights():
    assert rank_sum_weights([SAFETY, COST, PARK]) == {
        SAFETY: Fraction(1, 2),
        COST: Fraction(1, 3),
        PARK: Fraction(1, 6),
    }
    assert rank_sum_weights([PARK, COMMUTE]) == {PARK: Fraction(2, 3), COMMUTE: Fraction(1, 3)}
    assert rank_sum_weights([COST]) == {COST: 1}


def test_default_priorities_are_commute_then_cost():
    assert resolve_priorities([]) == ([COMMUTE, COST], True)
    assert resolve_priorities([PARK]) == ([PARK], False)


@pytest.mark.parametrize(
    "priorities", [[COMMUTE, COST, SAFETY, PARK], [COST, COST]], ids=["four", "duplicate"]
)
def test_invalid_priorities_raise(priorities):
    with pytest.raises(ValueError):
        resolve_priorities(priorities)


# ---------- 전체 ----------


def test_filters_by_budget_and_commute():
    candidates = [
        dong("OK", [jeonse(9_000)], commute=40),
        dong("TOO_FAR", [jeonse(9_000)], commute=61),
        dong("NO_ROUTE", [jeonse(9_000)], commute=None),
        dong("TOO_EXPENSIVE", [jeonse(11_000)], commute=20),
    ]
    result = rank_regions(candidates, cond(max_commute=60), RATE)
    assert result.candidate_count == 1
    assert [r.bjd_code for r in result.regions] == ["OK"]


def test_no_candidates_returns_empty_regions():
    result = rank_regions([dong("A", [jeonse(20_000)])], cond(), RATE)
    assert result.candidate_count == 0
    assert result.regions == []


def test_default_priorities_rank_by_commute_then_cost():
    candidates = [
        dong("FAST", [jeonse(9_000)], commute=20),
        dong("CHEAP", [jeonse(3_000)], commute=50),
        dong("MIDDLE", [jeonse(6_000)], commute=35),
    ]
    result = rank_regions(candidates, cond(), RATE)
    assert result.used_default_priorities
    assert result.weights == {COMMUTE: Fraction(2, 3), COST: Fraction(1, 3)}
    # FAST 100×2/3 + 0×1/3, MIDDLE 50, CHEAP 0×2/3 + 100×1/3
    assert [r.bjd_code for r in result.regions] == ["FAST", "MIDDLE", "CHEAP"]
    assert [r.total_score for r in result.regions] == [
        Fraction(200, 3),
        50,
        Fraction(100, 3),
    ]


def test_unchosen_factors_do_not_affect_rank():
    candidates = [
        dong("SAFE", [jeonse(9_000)], safety=90.0, park=0.0),
        dong("GREEN", [jeonse(9_000)], safety=10.0, park=100.0),
    ]
    result = rank_regions(candidates, cond(priorities=[PARK]), RATE)
    assert [r.bjd_code for r in result.regions] == ["GREEN", "SAFE"]
    assert set(result.regions[0].percentiles) == {PARK}


def test_full_tie_breaks_by_code():
    candidates = [
        dong("B", [jeonse(9_000)], safety=50.0, park=50.0),
        dong("A", [jeonse(9_000)], safety=50.0, park=50.0),
        dong("C", [jeonse(9_000)], safety=90.0, park=10.0),
    ]
    result = rank_regions(candidates, cond(priorities=[SAFETY, PARK]), RATE)
    # C: 안전 100·공원 0 → 200/3. A·B: 안전 25·공원 75 → 125/3로 모든 점수가 같아 코드 순
    assert [r.bjd_code for r in result.regions] == ["C", "A", "B"]


def test_tie_on_total_uses_first_priority_score():
    # 통근 2/3·비용 1/3: X(통근 100, 비용 0) = W(통근 50, 비용 100) = 200/3
    candidates = [
        dong("W", [jeonse(1_000)], commute=30),
        dong("X", [jeonse(9_000)], commute=10),
        dong("Y", [jeonse(5_000)], commute=50),
    ]
    result = rank_regions(candidates, cond(priorities=[COMMUTE, COST]), RATE)
    by_code = {r.bjd_code: r for r in result.regions}
    assert by_code["W"].total_score == by_code["X"].total_score == Fraction(200, 3)
    # 총점이 같으면 1순위(통근) 점수가 높은 X가 먼저
    assert [r.bjd_code for r in result.regions] == ["X", "W", "Y"]


def test_top_five_only_and_same_input_same_order():
    candidates = [dong(f"D{i}", [jeonse(9_000)], commute=10 + i) for i in range(8)]
    first = rank_regions(candidates, cond(), RATE)
    again = rank_regions(list(reversed(candidates)), cond(), RATE)
    assert first.candidate_count == 8
    assert [r.rank for r in first.regions] == [1, 2, 3, 4, 5]
    assert [r.bjd_code for r in first.regions] == ["D0", "D1", "D2", "D3", "D4"]
    assert [r.bjd_code for r in again.regions] == [r.bjd_code for r in first.regions]


def test_fitting_prices_are_kept_for_cards():
    cheap = jeonse(5_000, building=DETACHED, area=U20)
    expensive = jeonse(20_000)
    result = rank_regions([dong("A", [cheap, expensive])], cond(), RATE)
    assert result.regions[0].fitting_prices == [cheap]
