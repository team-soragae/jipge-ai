"""보증금 비율(DEPOSIT_RATIO) 판정. (ai #122, 담당: 화영)

비율(%) = (말소되지 않은 근저당 채권최고액 합계 + 보증금) ÷ 매매 시세 × 100  (설계서 7.2.1절)

판정
    70% 미만             → NO_SIGNAL     CONTRACT_DEPOSIT_RATIO_LOW
    70% 이상 80% 미만    → CHECK_NEEDED  CONTRACT_DEPOSIT_RATIO_MEDIUM
    80% 이상             → SIGNAL        CONTRACT_DEPOSIT_RATIO_HIGH
    시세 없음            → UNKNOWN       CONTRACT_SALE_PRICE_UNAVAILABLE
    채권최고액을 모름    → UNKNOWN       CONTRACT_DEPOSIT_RATIO_UNREADABLE
경계는 반올림하지 않은 정확한 값으로 비교한다(79.96%는 80% 미만). 화면 표시는 소수 첫째 자리.

결과는 등기부 판정(risk_rules.judge_registry)과 같은 Finding이라 aggregate()에 같이 넣는다.

호출 흐름
    mortgage_claim_total(findings)                   등기부 판정의 근저당 항목에서 채권최고액 합계
    judge_deposit_ratio(deposit, claims, sale_price) 비율 계산과 판정 → Finding
"""

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    Finding,
)
from app.domains.contract.risk.sale_price import SalePrice

CODE = "DEPOSIT_RATIO"
ACTION_KEY = "CHECK_DEPOSIT_RATIO"  # 권장 확인 조치

# 기준값(%). 바꾸면 risk_rules.RULE_VERSION을 올린다(설계서 7.4절)
CHECK_NEEDED_FROM = 70  # 이 값 이상이면 확인 필요
SIGNAL_FROM = 80  # 이 값 이상이면 위험 신호

PERCENT = 100
DISPLAY_STEP = Decimal("0.1")  # 화면 표시 단위: 소수 첫째 자리(설계서 7.2.1절)


def mortgage_claim_total(findings: list[Finding]) -> int | None:
    """등기부 판정 결과에서 근저당 채권최고액 합계(원)를 꺼낸다. 알 수 없으면 None.

    근저당이 없으면(NO_SIGNAL) 0, 읽지 못했거나(UNKNOWN) 금액을 모르는 근저당이 있으면 None.
    judge_registry()는 규칙마다 Finding을 하나씩 만들어서 MORTGAGE도 하나다. 그 하나를 읽는다.
    """
    for finding in findings:
        if finding.code != "MORTGAGE":
            continue
        if finding.level == LEVEL_NO_SIGNAL:
            return 0
        if finding.level == LEVEL_UNKNOWN or not finding.values:
            return None
        total = finding.values.get("maxClaimTotalKrw")
        return total if isinstance(total, int) and not isinstance(total, bool) else None
    return None


def _display_percent(ratio: Fraction) -> float:
    """화면 표시용 비율. 소수 첫째 자리에서 반올림한다(79.96 → 80.0)."""
    # Fraction의 분자와 분모를 가져와 Decimal로 변환한 다음 나누기
    exact = Decimal(ratio.numerator) / Decimal(ratio.denominator)
    return float(exact.quantize(DISPLAY_STEP, rounding=ROUND_HALF_UP))


def judge_deposit_ratio(
    deposit_krw: int, claim_total_krw: int | None, sale_price: SalePrice
) -> Finding:
    """보증금 비율을 계산해 판정한다. 예외를 내지 않고, 계산할 수 없으면 UNKNOWN을 돌려준다.

    deposit_krw: 보증금(원)
    claim_total_krw: 근저당 채권최고액 합계(원). mortgage_claim_total() 결과
    sale_price: 매매 시세(sale_price.estimate_sale_price() 결과)
    """
    # 설명용 값. 판정이 확인 불가여도 아는 값은 보여 준다
    values: dict[str, Any] = {
        "depositKrw": deposit_krw,
        "maxClaimTotalKrw": claim_total_krw,
        "salePriceKrw": sale_price.amount_krw,
        "salePriceBasis": sale_price.basis,
        "salePriceScope": sale_price.scope,
        "tradeCount": sale_price.trade_count,
        "areaAdjusted": sale_price.area_adjusted,
        # 가장 최근 거래 계약일(YYYY-MM-DD). 보고서에서 시세가 얼마나 최근인지 보여 준다
        "latestDealDate": (
            sale_price.latest_deal_date.isoformat() if sale_price.latest_deal_date else None
        ),
    }

    if sale_price.amount_krw is None or sale_price.amount_krw <= 0:
        return Finding(CODE, LEVEL_UNKNOWN, "CONTRACT_SALE_PRICE_UNAVAILABLE", values=values)
    if claim_total_krw is None:
        # 근저당을 읽지 못했거나 금액을 모르면 합계를 낼 수 없다. 0으로 보면 비율이 낮게 나온다
        return Finding(CODE, LEVEL_UNKNOWN, f"CONTRACT_{CODE}_UNREADABLE", values=values)

    # 비율(%) = (말소되지 않은 근저당 채권최고액 합계 + 보증금) ÷ 매매 시세 × 100
    # Fraction은 분자와 분모 형태로 값을 유지하므로,
    # 계산 과정에서 반올림 오차 없이 정확한 비율로 경계값을 비교할 수 있다.
    ratio = Fraction(claim_total_krw + deposit_krw, sale_price.amount_krw) * PERCENT
    values["ratioPercent"] = _display_percent(ratio)

    if ratio >= SIGNAL_FROM:
        level, reason = LEVEL_SIGNAL, f"CONTRACT_{CODE}_HIGH"
    elif ratio >= CHECK_NEEDED_FROM:
        level, reason = LEVEL_CHECK_NEEDED, f"CONTRACT_{CODE}_MEDIUM"
    else:
        level, reason = LEVEL_NO_SIGNAL, f"CONTRACT_{CODE}_LOW"

    # 권장 확인 조치는 위험 신호 없음이면 붙이지 않는다(risk_rules와 같은 규칙)
    action_key = None if level == LEVEL_NO_SIGNAL else ACTION_KEY
    return Finding(CODE, level, reason, values=values, action_key=action_key)
