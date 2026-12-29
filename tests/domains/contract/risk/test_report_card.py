"""RiskReportCard Card Adapter 테스트 (설계서 9.2·9.3절). 모든 값은 합성 데이터다."""

import json
from datetime import UTC, date, datetime

import pytest

from app.domains.contract.risk.report import build_report
from app.domains.contract.risk.report_card import build_risk_report_card, fallback_text
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_UNKNOWN,
    Evidence,
    Finding,
)
from app.domains.contract.risk.sale_price import BASIS_TRADE_MEDIAN, SCOPE_SAME_DONG, SalePrice

ANALYZED_AT = datetime(2026, 12, 27, 5, 30, tzinfo=UTC)  # 한국 시간 12/27
PRICE = SalePrice(BASIS_TRADE_MEDIAN, 500_000_000, SCOPE_SAME_DONG, 4, True, date(2026, 12, 26))

MORTGAGE = Finding(
    "MORTGAGE",
    LEVEL_CHECK_NEEDED,
    "CONTRACT_MORTGAGE_EXISTS",
    evidence=(Evidence("EULGU", "1", "2021-03-02", "○○은행"),),
    values={"maxClaimTotalKrw": 240_000_000},
    action_key="CHECK_MORTGAGE_BALANCE",
)
AUCTION_NONE = Finding("AUCTION", LEVEL_NO_SIGNAL, "CONTRACT_AUCTION_NONE")
USE_UNKNOWN = Finding("BUILDING_USE", LEVEL_UNKNOWN, "CONTRACT_BUILDING_USE_UNREADABLE")

ADDRESS = "서울특별시 마포구 월드컵로 999"

# 카드 props 필드 (설계서 9.2절). 이 밖의 필드는 카드로 나가지 않는다
CARD_PROPS = {
    "overallLevel",
    "counts",
    "addressMasked",
    "depositKrw",
    "issuedDate",
    "issuedDateWarning",
    "salePrice",
    "findings",
    "uncheckedItems",
    "notices",
    "analyzedAt",
}


def _result(findings, *, address=ADDRESS, dong="101동", ho="1203", notes=("MULTI_TENANT",)):
    report = build_report(
        findings,
        building_notes=notes,
        registry_fields=[{"key": "issuedDate", "value": "2026-12-20", "status": "EXTRACTED"}],
        sale_price=PRICE,
        deposit_krw=300_000_000,
        address=address,
        dong=dong,
        ho=ho,
        analyzed_at=ANALYZED_AT,
    )
    return report.model_dump(mode="json")


def test_card_has_type_version_and_allowed_props_only():
    """보고서에 있어도 요약 문장·참고 안내·주소 원문은 카드에 넣지 않는다(allowlist)."""
    card = build_risk_report_card(_result([MORTGAGE, AUCTION_NONE]))

    assert (card["type"], card["schemaVersion"]) == ("RiskReportCard", 1)
    assert set(card["props"]) == CARD_PROPS
    assert "summaryText" not in card["props"] and "buildingNotes" not in card["props"]


def test_card_values_match_report():
    """카드의 수치·판정은 보고서와 같다(NFR-014). 이름만 camelCase로 바꾼다."""
    result = _result([MORTGAGE, USE_UNKNOWN])
    data = result["data"]
    props = build_risk_report_card(result)["props"]

    assert props["overallLevel"] == data["overall_level"] == LEVEL_CHECK_NEEDED
    assert props["counts"] == {"signal": 0, "checkNeeded": 1, "unknown": 1}
    assert props["depositKrw"] == data["deposit_krw"]
    assert (props["issuedDate"], props["issuedDateWarning"]) == ("2026-12-20", False)
    assert props["salePrice"] == {"amountKrw": 500_000_000, "basis": BASIS_TRADE_MEDIAN}
    assert props["uncheckedItems"] == data["unchecked_items"]
    assert props["notices"] == data["notices"]
    assert props["analyzedAt"] == data["analyzed_at"]


def test_card_finding_omits_empty_values_and_action():
    """values·actionKey는 있을 때만 넣는다(목업 카드와 같은 모양)."""
    findings = build_risk_report_card(_result([MORTGAGE, AUCTION_NONE]))["props"]["findings"]

    assert findings == [
        {
            "code": "MORTGAGE",
            "level": LEVEL_CHECK_NEEDED,
            "reasonCode": "CONTRACT_MORTGAGE_EXISTS",
            "evidence": [
                {
                    "section": "EULGU",
                    "rankNo": "1",
                    "registeredAt": "2021-03-02",
                    "holderMasked": "○○은행",
                }
            ],
            "values": {"maxClaimTotalKrw": 240_000_000},
            "actionKey": "CHECK_MORTGAGE_BALANCE",
        },
        {
            "code": "AUCTION",
            "level": LEVEL_NO_SIGNAL,
            "reasonCode": "CONTRACT_AUCTION_NONE",
            "evidence": [],
        },
    ]


def test_card_masks_ho_everywhere():
    """카드 어디에도 호수 원문이 없다. 주소는 동까지 남기고 호수만 가린다."""
    card = build_risk_report_card(_result([MORTGAGE]))

    assert card["props"]["addressMasked"] == "서울특별시 마포구 월드컵로 999, 101동 ****호"
    assert "1203" not in json.dumps(card, ensure_ascii=False)


def test_card_builds_fallback_text_from_template():
    """시군구·도로명, 한국 날짜, 등급 문구, 세 개수. 0건도 적는다(설계서 9.3절)."""
    card = build_risk_report_card(_result([MORTGAGE, USE_UNKNOWN]))

    assert card["fallbackText"] == (
        "마포구 월드컵로 등기부 분석(12/27): 확인 필요 - "
        "위험 신호 0건, 확인 필요 1건, 확인 불가 1건"
    )


def test_fallback_text_has_no_building_number_or_amount():
    """건물번호 이하 주소, 금액은 넣지 않는다(LLM에 매 턴 들어간다)."""
    text = build_risk_report_card(_result([MORTGAGE]))["fallbackText"]

    assert "999" not in text and "101" not in text
    assert "300000000" not in text and "240000000" not in text
    assert len(text) <= 500  # 공통 계약 7.1절


def test_fallback_text_omits_address_when_unreadable():
    """시군구를 찾지 못하면 주소 없이 쓴다."""
    data = _result([AUCTION_NONE], address="세종특별자치시 가상로 999")["data"]

    assert fallback_text(data) == (
        "등기부 분석(12/27): 위험 신호 없음 - 위험 신호 0건, 확인 필요 0건, 확인 불가 0건"
    )


def test_fallback_date_uses_korea_time():
    """UTC로는 12/26 밤이어도 한국 시간 12/27이면 12/27로 적는다."""
    data = _result([AUCTION_NONE])["data"]
    data["analyzed_at"] = "2026-12-26T16:00:00Z"

    assert "(12/27)" in fallback_text(data)


@pytest.mark.parametrize("findings", [[MORTGAGE], [AUCTION_NONE, USE_UNKNOWN]])
def test_card_is_same_for_same_result(findings):
    """같은 입력이면 항상 같은 카드가 나온다(D-34)."""
    result = _result(findings)

    assert build_risk_report_card(result) == build_risk_report_card(result)
