"""추천 순위 계산 테스트. 실제 시세 대신 작은 가짜 동네로 검증한다. (설계서 5.1~5.6)"""

from dataclasses import replace
from fractions import Fraction

import pytest

from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType
from app.domains.housing.ranking import (
    Candidate,
    Conditions,
    HousingPriority,
    PriceRow,
    RelaxSuggestion,
    RentTypeAdvice,
    advise_rent_type,
    conversion_rate_pct,
    dong_cost_krw,
    fits_budget,
    fitting_prices,
    matching_pair,
    monthly_cost_krw,
    percentiles,
    rank_regions,
    rank_sum_weights,
    relax_suggestions,
    representative,
    representatives_by_rent_type,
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
    scores = {"SAFETY": safety, "CONVENIENCE": convenience, "PARK": park}
    # None으로 넘긴 요소는 점수가 없는 동으로 만든다
    return Candidate(code, prices, commute, {k: v for k, v in scores.items() if v is not None})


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


# ---------- 점수 없는 생활 요소 ----------


def test_missing_factor_is_dropped_and_weights_recomputed():
    # B 동에 안전 점수가 없다 → 안전을 빼고 통근 하나로만(100%) 순위를 매긴다
    cands = [
        dong("A", [jeonse(5_000)], commute=40, safety=90.0),
        dong("B", [jeonse(5_000)], commute=20, safety=None),
    ]
    r = rank_regions(cands, cond(priorities=(SAFETY, COMMUTE)), RATE)
    assert r.missing_factors == [SAFETY]
    assert r.priorities == [COMMUTE]
    assert r.weights == {COMMUTE: Fraction(1)}
    assert not r.used_default_priorities
    assert [x.bjd_code for x in r.regions] == ["B", "A"]


def test_all_chosen_factors_missing_falls_back_to_default():
    cands = [dong("A", [jeonse(5_000)], park=None), dong("B", [jeonse(6_000)], park=70.0)]
    r = rank_regions(cands, cond(priorities=(PARK,)), RATE)
    assert r.missing_factors == [PARK]
    assert r.priorities == [COMMUTE, COST]
    assert r.used_default_priorities


def test_missing_factor_outside_candidates_is_ignored():
    # 점수가 없는 C는 통근으로 떨어졌으니 안전을 빼지 않는다
    cands = [
        dong("A", [jeonse(5_000)], safety=80.0),
        dong("B", [jeonse(5_000)], safety=60.0),
        dong("C", [jeonse(5_000)], commute=90, safety=None),
    ]
    r = rank_regions(cands, cond(priorities=(SAFETY,)), RATE)
    assert r.missing_factors == []
    assert [x.bjd_code for x in r.regions] == ["A", "B"]


# ---------- 카드에 붙일 값 (설계서 5.5) ----------


def test_representative_prices_one_per_rent_type_jeonse_first():
    rows = [
        monthly(1_000, 50, count=30),
        jeonse(9_000, count=5),
        jeonse(8_000, count=20),
    ]
    reps = representatives_by_rent_type(rows, RATE)
    assert reps == [rows[2], rows[0]]  # 전세 대표(거래 많은 것) → 월세 대표


def test_region_has_representative_prices_for_chosen_rent_types_only():
    cands = [dong("A", [jeonse(5_000), monthly(1_000, 40)])]
    r = rank_regions(cands, cond(), RATE)  # 전세만 골랐다
    assert [p.rent_type for p in r.regions[0].representative_prices] == [JEONSE]


def test_strengths_are_chosen_factors_at_or_above_50_top_two():
    # 3곳: 통근 A 최고(100), 안전 A 중간(50), 공원 A 최저(0)
    cands = [
        dong("A", [jeonse(5_000)], commute=10, safety=50.0, park=10.0),
        dong("B", [jeonse(5_000)], commute=20, safety=90.0, park=50.0),
        dong("C", [jeonse(5_000)], commute=30, safety=10.0, park=90.0),
    ]
    r = rank_regions(cands, cond(priorities=(PARK, SAFETY, COMMUTE)), RATE)
    by_code = {x.bjd_code: x for x in r.regions}
    assert by_code["A"].strengths == [COMMUTE, SAFETY]  # 100, 50 (50은 포함)
    assert by_code["C"].strengths == [PARK]  # 공원 100, 안전·통근 0


def test_strength_tie_keeps_priority_order():
    cands = [
        dong("A", [jeonse(5_000)], commute=10, safety=90.0),
        dong("B", [jeonse(5_000)], commute=20, safety=10.0),
    ]
    r = rank_regions(cands, cond(priorities=(SAFETY, COMMUTE)), RATE)
    assert r.regions[0].strengths == [SAFETY, COMMUTE]  # 둘 다 100 → 1순위 먼저


# ---------- 결과 없음 완화 제안 (설계서 5.6) ----------


def test_commute_relax_stops_at_first_value_with_results():
    cands = [dong("A", [jeonse(5_000)], commute=55), dong("B", [jeonse(5_000)], commute=62)]
    got = relax_suggestions(cands, cond(max_commute=40))
    assert got[0] == RelaxSuggestion("conditions.commute.maxMinutes", 60, 1)  # 50분은 0곳


def test_commute_relax_stops_at_120():
    cands = [dong("A", [jeonse(5_000)], commute=125)]
    assert relax_suggestions(cands, cond(max_commute=110)) == []


def test_area_relax_adds_neighbor_band_as_full_list():
    cands = [dong("A", [jeonse(5_000, area=A40_60)])]
    got = relax_suggestions(cands, cond(areas=(U20, A20_40)))
    assert got == [
        RelaxSuggestion("conditions.housing.areaBands", ["UNDER_20", "A20_40", "A40_60"], 1)
    ]


def test_area_relax_picks_neighbor_with_more_regions():
    cands = [
        dong("A", [jeonse(5_000, area=U20)]),
        dong("B", [jeonse(5_000, area=A40_60)]),
        dong("C", [jeonse(5_000, area=A40_60)]),
    ]
    got = relax_suggestions(cands, cond(areas=(A20_40,)))
    assert got == [RelaxSuggestion("conditions.housing.areaBands", ["A20_40", "A40_60"], 2)]


def test_building_relax_adds_all_unchosen_types():
    cands = [dong("A", [jeonse(5_000, building=DETACHED)])]
    got = relax_suggestions(cands, cond(buildings=(OFFICETEL,)))
    assert got == [
        RelaxSuggestion(
            "conditions.housing.buildingTypes", ["APT", "ROW_HOUSE", "OFFICETEL", "DETACHED"], 1
        )
    ]


def test_building_relax_is_skipped_when_all_types_still_find_nothing():
    # 유형을 4종 다 넣어도 예산(1억, 1.5배까지)을 넘으면 유형 제안을 하지 않는다 (ai #70)
    cands = [dong("A", [jeonse(50_000, building=DETACHED)])]
    assert relax_suggestions(cands, cond(buildings=(OFFICETEL,))) == []


def test_rent_relax_steps_by_50k_up_to_150_percent():
    c = cond(deposit_krw=10_000_000, rent_krw=400_000, rent_types=(MONTHLY,))
    near = [dong("A", [monthly(1_000, 50)])]  # 40 → 45 → 50만원에서 1곳
    assert relax_suggestions(near, c) == [
        RelaxSuggestion("conditions.budget.monthlyRentMaxKrw", 500_000, 1)
    ]
    far = [dong("A", [monthly(1_000, 61)])]  # 상한 60만원(1.5배)을 넘는다
    assert relax_suggestions(far, c) == []


def test_deposit_relax_steps_by_10m_up_to_150_percent():
    c = cond(deposit_krw=100_000_000)
    near = [dong("A", [jeonse(12_000)])]  # 1억 → 1.1억 → 1.2억에서 1곳
    assert relax_suggestions(near, c) == [
        RelaxSuggestion("conditions.budget.depositMaxKrw", 120_000_000, 1)
    ]
    far = [dong("A", [jeonse(15_001)])]  # 상한 1.5억을 넘는다
    assert relax_suggestions(far, c) == []


def test_relax_order_and_max_three():
    # 통근·면적·유형·보증금 네 가지 모두 풀면 나오는 동을 하나씩 둔다
    cands = [
        dong("A", [jeonse(5_000, building=OFFICETEL)], commute=70),  # 통근만 걸림
        dong("B", [jeonse(5_000, building=OFFICETEL, area=A40_60)]),  # 면적만
        dong("C", [jeonse(5_000, building=DETACHED)]),  # 유형만
        dong("D", [jeonse(10_500, building=OFFICETEL)]),  # 보증금만
    ]
    got = relax_suggestions(cands, cond(buildings=(OFFICETEL,)))
    assert [s.path for s in got] == [
        "conditions.commute.maxMinutes",
        "conditions.housing.areaBands",
        "conditions.housing.buildingTypes",
    ]


def test_rank_regions_adds_relax_suggestions_only_when_empty():
    cands = [dong("A", [jeonse(5_000)], commute=65)]
    empty = rank_regions(cands, cond(max_commute=60), RATE)
    assert empty.candidate_count == 0
    assert empty.relax_suggestions == [RelaxSuggestion("conditions.commute.maxMinutes", 70, 1)]
    found = rank_regions(cands, cond(max_commute=70), RATE)
    assert found.relax_suggestions == []


# ---------- 조건 변경 재추천 (REQ-026, ai #43) ----------

# 완화 제안의 state 경로 → Tool 조건 필드.
# Agent가 conditions.update로 합친 뒤 다시 부르는 것을 흉내 낸다
RELAX_FIELDS = {
    "conditions.commute.maxMinutes": ("max_commute_minutes", None),
    "conditions.housing.areaBands": ("area_bands", AreaBand),
    "conditions.housing.buildingTypes": ("building_types", BuildingType),
    "conditions.budget.monthlyRentMaxKrw": ("max_monthly_rent_krw", None),
    "conditions.budget.depositMaxKrw": ("max_deposit_krw", None),
}


def apply_suggestion(c, suggestion):
    """제안 하나만 반영한 조건. 나머지 조건은 그대로 둔다."""
    field_name, enum = RELAX_FIELDS[suggestion.path]
    value = [enum(v) for v in suggestion.value] if enum else suggestion.value
    return replace(c, **{field_name: value})


def assert_suggestions_match_rerun(cands, c):
    first = rank_regions(cands, c, RATE)
    assert first.regions == [] and first.relax_suggestions
    for s in first.relax_suggestions:
        again = rank_regions(cands, apply_suggestion(c, s), RATE)
        # 제안에 적은 곳 수와 다시 추천한 후보 수가 같다 (카드에는 최대 5곳)
        assert again.candidate_count == s.region_count
        assert len(again.regions) == min(s.region_count, 5)


def test_commute_area_building_suggestions_match_rerun():
    base = dict(deposit=1_000, rent=40)
    cands = [
        dong("A", [monthly(**base, area=U20)], commute=30),  # 통근을 30분으로 늘리면
        dong("B", [monthly(**base, area=A20_40)], commute=20),  # 20~40㎡를 더하면
        dong("C", [monthly(**base, area=U20, building=APT)], commute=20),  # 아파트를 더하면
    ]
    c = cond(
        deposit_krw=10_000_000,
        rent_krw=400_000,
        max_commute=20,
        rent_types=(MONTHLY,),
        buildings=(OFFICETEL,),
        areas=(U20,),
    )
    paths = [s.path for s in rank_regions(cands, c, RATE).relax_suggestions]
    assert paths == [
        "conditions.commute.maxMinutes",
        "conditions.housing.areaBands",
        "conditions.housing.buildingTypes",
    ]
    assert_suggestions_match_rerun(cands, c)


def test_rent_and_deposit_suggestions_match_rerun():
    cands = [
        dong("A", [monthly(2_000, 45)], commute=20),  # 월세 상한을 45만으로 올리면
        dong("B", [monthly(3_000, 40)], commute=20),  # 보증금 상한을 3,000만으로 올리면
    ]
    c = cond(
        deposit_krw=20_000_000,
        rent_krw=400_000,
        max_commute=20,
        rent_types=(MONTHLY,),
        areas=tuple(AreaBand),  # 면적·주택 유형은 이미 전부 골라서 풀 수 없다
    )
    paths = [s.path for s in rank_regions(cands, c, RATE).relax_suggestions]
    assert paths == ["conditions.budget.monthlyRentMaxKrw", "conditions.budget.depositMaxKrw"]
    assert_suggestions_match_rerun(cands, c)


# ---------- 전세·월세 추천 (설계서 6, ai #42) ----------

BOTH = (JEONSE, MONTHLY)


def test_conversion_rate_matches_design_example():
    # 설계서 6 예: 전세 1억 4,500만, 월세 1,000만/55만 → 660만 ÷ 1억 3,500만 = 4.888…%
    rate = conversion_rate_pct(jeonse(14_500), monthly(1_000, 55))
    assert rate == Fraction(660, 135)
    assert round(float(rate), 2) == 4.89


def test_conversion_rate_is_none_when_monthly_deposit_is_not_smaller():
    assert conversion_rate_pct(jeonse(5_000), monthly(5_000, 30)) is None  # 차이 0
    assert conversion_rate_pct(jeonse(5_000), monthly(6_000, 30)) is None  # 월세 보증금이 더 큼


def test_design_example_is_jeonse_favorable():
    # 4.89% − 3.56% = +1.33%p → 전세 유리
    rows = [jeonse(14_500), monthly(1_000, 55)]
    advice = advise_rent_type(rows, BOTH, Fraction("3.56"))
    assert advice == RentTypeAdvice(JEONSE, "MARKET_JEONSE", Fraction(660, 135))


@pytest.mark.parametrize(
    ("rent", "expected_type", "expected_code"),
    [
        # 전세 1억 1,000만, 월세 보증금 1,000만 → 차이 1억. 전환율 = 월세 × 12 ÷ 1억. 금리 3.6%
        (35, JEONSE, "MARKET_JEONSE"),  # 4.2% (+0.6%p): 월세가 비싼 편 → 전세 유리
        (34, None, "SIMILAR"),  # 4.08% (+0.48%p)
        (26, None, "SIMILAR"),  # 3.12% (−0.48%p)
        (25, MONTHLY, "MARKET_MONTHLY"),  # 3.0% (−0.6%p): 월세가 싼 편 → 월세 유리
    ],
)
def test_advice_compares_conversion_rate_with_rate(rent, expected_type, expected_code):
    advice = advise_rent_type([jeonse(11_000), monthly(1_000, rent)], BOTH, RATE)
    assert (advice.recommended_type, advice.reason_code) == (expected_type, expected_code)


def test_advice_boundary_is_similar():
    # 정확히 ±0.5%p는 비슷함 (경계 포함). 금리 3.6%, 보증금 차이 1억 2,000만원
    plus = [jeonse(13_000), monthly(1_000, 41)]  # 41×12÷12,000 = 4.1% (+0.5%p)
    minus = [jeonse(13_000), monthly(1_000, 31)]  # 31×12÷12,000 = 3.1% (−0.5%p)
    assert advise_rent_type(plus, BOTH, RATE).reason_code == "SIMILAR"
    assert advise_rent_type(minus, BOTH, RATE).reason_code == "SIMILAR"


def test_advice_when_only_one_rent_type_fits():
    only_jeonse = advise_rent_type([jeonse(5_000)], BOTH, RATE)
    only_monthly = advise_rent_type([monthly(1_000, 40)], BOTH, RATE)
    assert only_jeonse == RentTypeAdvice(JEONSE, "ONLY_JEONSE_FITS")
    assert only_monthly == RentTypeAdvice(MONTHLY, "ONLY_MONTHLY_FITS")


def test_advice_is_empty_when_user_chose_one_rent_type():
    assert advise_rent_type([jeonse(5_000)], (JEONSE,), RATE) == RentTypeAdvice()


def test_advice_not_comparable_without_same_combination():
    rows = [jeonse(5_000, building=APT), monthly(1_000, 40, building=OFFICETEL)]
    advice = advise_rent_type(rows, BOTH, RATE)
    assert advice == RentTypeAdvice(None, "NOT_COMPARABLE")


def test_advice_not_comparable_when_monthly_deposit_is_larger():
    rows = [jeonse(5_000), monthly(6_000, 20)]
    assert advise_rent_type(rows, BOTH, RATE).reason_code == "NOT_COMPARABLE"


def test_matching_pair_prefers_dong_then_count_then_cheaper():
    apt = [jeonse(9_000, building=APT, count=50), monthly(1_000, 40, building=APT, level=GU)]
    off = [jeonse(8_000, count=10), monthly(1_000, 45, count=10)]
    assert matching_pair(apt + off, RATE) == tuple(off)  # 둘 다 동 시세인 조합이 먼저

    many = [jeonse(9_000, building=APT, count=30), monthly(1_000, 40, building=APT, count=30)]
    assert matching_pair(many + off, RATE) == tuple(many)  # 거래 수 합 60 > 20

    cheap = [jeonse(7_000, building=APT), monthly(1_000, 45, building=APT)]
    assert matching_pair(cheap + off, RATE) == tuple(cheap)  # 같으면 더 싼 쪽


def test_representatives_use_matching_pair_when_both_fit():
    # 전세 대표만 보면 아파트(거래 많음), 월세 대표는 오피스텔뿐 → 같은 조합인 오피스텔로 맞춘다
    rows = [
        jeonse(9_000, building=APT, count=40),
        jeonse(8_000, count=5),
        monthly(1_000, 45, count=5),
    ]
    assert representatives_by_rent_type(rows, RATE) == [rows[1], rows[2]]


def test_region_carries_type_advice():
    cands = [dong("A", [jeonse(11_000), monthly(1_000, 25)])]
    c = cond(deposit_krw=200_000_000, rent_krw=500_000, rent_types=BOTH)
    r = rank_regions(cands, c, RATE)
    assert r.regions[0].type_advice.reason_code == "MARKET_MONTHLY"


def test_dong_cost_ignores_matching_pair():
    # 카드는 같은 조합(오피스텔)으로 맞추지만, 비용 점수는 유형마다 대표 조합으로 계산한다
    rows = [
        jeonse(9_000, building=APT, count=40),  # 전세 대표 (거래 가장 많음)
        jeonse(8_000, count=5),
        monthly(1_000, 45, count=5),
    ]
    expected = min(monthly_cost_krw(rows[0], RATE), monthly_cost_krw(rows[2], RATE))
    assert dong_cost_krw(rows, RATE) == expected
