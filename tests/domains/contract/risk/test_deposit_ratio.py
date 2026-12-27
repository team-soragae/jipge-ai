"""보증금 비율 판정 테스트 (설계서 7.2.1절). 모든 값은 합성 데이터다."""

from datetime import date

import pytest

from app.domains.contract.risk.deposit_ratio import judge_deposit_ratio, mortgage_claim_total
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    Finding,
    aggregate,
)
from app.domains.contract.risk.sale_price import (
    BASIS_TRADE_MEDIAN,
    BASIS_UNAVAILABLE,
    SCOPE_SAME_BUILDING,
    SalePrice,
)

# 시세 10억, 가장 최근 거래 2026-06-01
PRICE = SalePrice(
    BASIS_TRADE_MEDIAN,
    1_000_000_000,
    SCOPE_SAME_BUILDING,
    2,
    True,
    date(2026, 12, 25),
    date(2026, 6, 1),
)


@pytest.mark.parametrize(
    ("claims", "deposit", "level", "reason", "shown"),
    [
        # 설계서 7.5절 경계 사례: 69.9% / 70.0% / 79.9% / 80.0%
        (0, 699_000_000, LEVEL_NO_SIGNAL, "CONTRACT_DEPOSIT_RATIO_LOW", 69.9),
        (0, 799_000_000, LEVEL_CHECK_NEEDED, "CONTRACT_DEPOSIT_RATIO_MEDIUM", 79.9),
        # 화면에는 70.0으로 보이지만 70% 미만
        (0, 699_900_000, LEVEL_NO_SIGNAL, "CONTRACT_DEPOSIT_RATIO_LOW", 70.0),  # 69.99%
        (200_000_000, 500_000_000, LEVEL_CHECK_NEEDED, "CONTRACT_DEPOSIT_RATIO_MEDIUM", 70.0),
        # 79.96%는 화면에 80.0으로 보이지만 80% 미만이라 확인 필요
        (0, 799_600_000, LEVEL_CHECK_NEEDED, "CONTRACT_DEPOSIT_RATIO_MEDIUM", 80.0),
        (300_000_000, 500_000_000, LEVEL_SIGNAL, "CONTRACT_DEPOSIT_RATIO_HIGH", 80.0),  # 80%
        (500_000_000, 700_000_000, LEVEL_SIGNAL, "CONTRACT_DEPOSIT_RATIO_HIGH", 120.0),
    ],
)
def test_judge_deposit_ratio_compares_exact_boundaries(claims, deposit, level, reason, shown):
    finding = judge_deposit_ratio(deposit, claims, PRICE)

    assert (finding.level, finding.reason_code) == (level, reason)
    assert finding.values["ratioPercent"] == shown


def test_judge_deposit_ratio_keeps_values_for_explanation():
    finding = judge_deposit_ratio(500_000_000, 200_000_000, PRICE)

    assert finding.code == "DEPOSIT_RATIO"
    assert finding.action_key == "CHECK_DEPOSIT_RATIO"
    assert finding.values == {
        "depositKrw": 500_000_000,
        "maxClaimTotalKrw": 200_000_000,
        "salePriceKrw": 1_000_000_000,
        "salePriceBasis": BASIS_TRADE_MEDIAN,
        "salePriceScope": SCOPE_SAME_BUILDING,
        "tradeCount": 2,
        "areaAdjusted": True,
        "latestDealDate": "2026-06-01",
        "ratioPercent": 70.0,
    }


def test_judge_deposit_ratio_has_no_action_when_no_signal():
    assert judge_deposit_ratio(100_000_000, 0, PRICE).action_key is None


def test_judge_deposit_ratio_is_unknown_without_price():
    finding = judge_deposit_ratio(500_000_000, 0, SalePrice(BASIS_UNAVAILABLE))

    assert (finding.level, finding.reason_code) == (
        LEVEL_UNKNOWN,
        "CONTRACT_SALE_PRICE_UNAVAILABLE",
    )
    assert "ratioPercent" not in finding.values
    assert finding.action_key is None


def test_judge_deposit_ratio_is_unknown_without_claim_total():
    """근저당 금액을 모르면 0으로 보지 않는다. 0으로 보면 비율이 실제보다 낮게 나온다."""
    finding = judge_deposit_ratio(500_000_000, None, PRICE)

    assert (finding.level, finding.reason_code) == (
        LEVEL_UNKNOWN,
        "CONTRACT_DEPOSIT_RATIO_UNREADABLE",
    )


# ---------------------------------------------------------------- 근저당 합계 꺼내기


@pytest.mark.parametrize(
    ("findings", "expected"),
    [
        ([Finding("MORTGAGE", LEVEL_NO_SIGNAL, "CONTRACT_MORTGAGE_NONE")], 0),
        (
            [
                Finding(
                    "MORTGAGE",
                    LEVEL_CHECK_NEEDED,
                    "CONTRACT_MORTGAGE_EXISTS",
                    values={"maxClaimTotalKrw": 360_000_000},
                )
            ],
            360_000_000,
        ),
        # 금액을 모르는 근저당이 있음
        (
            [
                Finding(
                    "MORTGAGE",
                    LEVEL_CHECK_NEEDED,
                    "CONTRACT_MORTGAGE_EXISTS",
                    values={"maxClaimTotalKrw": None},
                )
            ],
            None,
        ),
        ([Finding("MORTGAGE", LEVEL_UNKNOWN, "CONTRACT_MORTGAGE_UNREADABLE")], None),
        ([], None),  # 근저당 항목이 없음
    ],
)
def test_mortgage_claim_total_reads_mortgage_finding(findings, expected):
    assert mortgage_claim_total(findings) == expected


def test_aggregate_ignores_unknown_ratio_when_price_unavailable():
    """설계서 7.5절: 시세 없음 + 다른 항목 해당 없음 → 전체 NO_SIGNAL, 확인 불가 1건."""
    registry = [Finding("MORTGAGE", LEVEL_NO_SIGNAL, "CONTRACT_MORTGAGE_NONE")]
    ratio = judge_deposit_ratio(300_000_000, 0, SalePrice(BASIS_UNAVAILABLE))

    summary = aggregate([*registry, ratio])

    assert summary.overall_level == LEVEL_NO_SIGNAL
    assert summary.counts.unknown == 1


def test_aggregate_counts_ratio_signal_in_overall_level():
    """보증금 비율 위험 신호는 등기부 판정과 같이 전체 등급에 들어간다."""
    registry = [Finding("MORTGAGE", LEVEL_NO_SIGNAL, "CONTRACT_MORTGAGE_NONE")]
    ratio = judge_deposit_ratio(900_000_000, mortgage_claim_total(registry), PRICE)

    assert aggregate([*registry, ratio]).overall_level == LEVEL_SIGNAL
