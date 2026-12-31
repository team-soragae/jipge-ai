"""위험분석 보고서 조립 테스트 (설계서 8절, 9.5절). 모든 값은 합성 데이터다."""

import json
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from app.domains.contract.risk.report import (
    LEVEL_LABELS,
    NOTICE_TEXTS,
    SUMMARY_REGISTRY_UNREAD,
    SUMMARY_TEMPLATES,
    UNCHECKED_ITEMS,
    build_report,
)
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    RULE_VERSION,
    Evidence,
    Finding,
)
from app.domains.contract.risk.sale_price import (
    BASIS_TRADE_MEDIAN,
    BASIS_UNAVAILABLE,
    SCOPE_SAME_DONG,
    SalePrice,
)

# 분석 시각: 한국 시간 2026-12-27 14:30
ANALYZED_AT = datetime(2026, 12, 27, 5, 30, tzinfo=UTC)

PRICE = SalePrice(
    BASIS_TRADE_MEDIAN,
    500_000_000,
    SCOPE_SAME_DONG,
    4,
    True,
    loaded_on=date(2026, 12, 26),
    latest_deal_date=date(2026, 11, 3),
)
NO_PRICE = SalePrice(BASIS_UNAVAILABLE)

MORTGAGE = Finding(
    "MORTGAGE",
    LEVEL_CHECK_NEEDED,
    "CONTRACT_MORTGAGE_EXISTS",
    evidence=(Evidence("EULGU", "1", "2021-03-02", "○○은행"),),
    values={"maxClaimTotalKrw": 240_000_000},
    action_key="CHECK_MORTGAGE_BALANCE",
)
AUCTION_NONE = Finding("AUCTION", LEVEL_NO_SIGNAL, "CONTRACT_AUCTION_NONE")
AUCTION = Finding(
    "AUCTION",
    LEVEL_SIGNAL,
    "CONTRACT_AUCTION_EXISTS",
    evidence=(Evidence("GAPGU", "4", "2025-10-01", "홍*동"),),
    action_key="AVOID_OR_EXPERT_CHECK",
)
USE_UNKNOWN = Finding("BUILDING_USE", LEVEL_UNKNOWN, "CONTRACT_BUILDING_USE_UNREADABLE")
ADDRESS_SAME = Finding(
    "ADDRESS_MATCH",
    LEVEL_NO_SIGNAL,
    "CONTRACT_ADDRESS_MATCH_SAME",
    values={"compared": ["HO", "ROAD"], "different": []},
)


def _fields(issued_date: object = "2026-12-20") -> list[dict[str, object]]:
    return [
        {"key": "issuedDate", "value": issued_date, "source": "PDF_TEXT", "status": "EXTRACTED"}
    ]


def _report(findings, *, sale_price=PRICE, fields=None, notes=(), analyzed_at=ANALYZED_AT):
    return build_report(
        findings,
        building_notes=notes,
        registry_fields=_fields() if fields is None else fields,
        sale_price=sale_price,
        deposit_krw=300_000_000,
        address="서울특별시 마포구 월드컵로 999",
        dong="101동",
        ho="1203",
        analyzed_at=analyzed_at,
    )


def _codes(notices: list[dict[str, str]]) -> list[str]:
    return [n["code"] for n in notices]


# ---------------------------------------------------------------------------
# 요약과 항목 순서
# ---------------------------------------------------------------------------


def test_report_orders_findings_by_level():
    """위험 신호 → 확인 필요 → 확인 불가 → 신호 없음. 같은 결과끼리는 들어온 순서를 지킨다."""
    data = _report([AUCTION_NONE, MORTGAGE, ADDRESS_SAME, USE_UNKNOWN, AUCTION]).data

    assert [f["code"] for f in data["findings"]] == [
        "AUCTION",
        "MORTGAGE",
        "BUILDING_USE",
        "AUCTION",
        "ADDRESS_MATCH",
    ]
    assert [f["level"] for f in data["findings"]] == [
        LEVEL_SIGNAL,
        LEVEL_CHECK_NEEDED,
        LEVEL_UNKNOWN,
        LEVEL_NO_SIGNAL,
        LEVEL_NO_SIGNAL,
    ]


def test_report_keeps_finding_values_unchanged():
    """판정 값(근거, values, 권장 조치)은 바꾸지 않고 옮긴다(NFR-014)."""
    finding = _report([MORTGAGE]).data["findings"][0]

    assert finding == {
        "code": "MORTGAGE",
        "level": LEVEL_CHECK_NEEDED,
        "reason_code": "CONTRACT_MORTGAGE_EXISTS",
        "evidence": [
            {
                "section": "EULGU",
                "rank_no": "1",
                "registered_at": "2021-03-02",
                "holder_masked": "○○은행",
            }
        ],
        "values": {"maxClaimTotalKrw": 240_000_000},
        "action_key": "CHECK_MORTGAGE_BALANCE",
    }


@pytest.mark.parametrize(
    ("findings", "level", "counts", "text"),
    [
        (
            [AUCTION, MORTGAGE],
            LEVEL_SIGNAL,
            {"signal": 1, "check_needed": 1, "unknown": 0},
            "계약 전에 반드시 확인해야 할 위험 신호가 1건 있어요.",
        ),
        (
            [MORTGAGE, AUCTION_NONE],
            LEVEL_CHECK_NEEDED,
            {"signal": 0, "check_needed": 1, "unknown": 0},
            "위험 신호는 없지만 계약 전에 확인이 필요한 항목이 1건 있어요.",
        ),
        (
            [AUCTION_NONE, ADDRESS_SAME],
            LEVEL_NO_SIGNAL,
            {"signal": 0, "check_needed": 0, "unknown": 0},
            SUMMARY_TEMPLATES[LEVEL_NO_SIGNAL],
        ),
    ],
)
def test_report_summary_by_overall_level(findings, level, counts, text):
    data = _report(findings).data

    assert data["overall_level"] == level
    assert data["counts"] == counts
    assert data["summary_text"] == text


def test_report_summary_adds_unknown_count():
    """확인 불가 항목이 있으면 개수 문장을 붙이고, 전체 등급 계산에서는 뺀다."""
    data = _report([AUCTION_NONE, USE_UNKNOWN]).data

    assert data["overall_level"] == LEVEL_NO_SIGNAL
    assert data["counts"]["unknown"] == 1
    assert data["summary_text"].endswith(" 확인하지 못한 항목이 1건 있어요.")


def test_report_does_not_say_no_signal_when_registry_is_unread():
    """등기부 항목을 읽지 못했으면 "위험 신호는 없지만"이라고 쓰지 않는다."""
    unread = Finding("SEIZURE", LEVEL_UNKNOWN, "CONTRACT_SEIZURE_UNREADABLE")

    for findings in ([AUCTION_NONE, unread], [MORTGAGE, unread]):
        data = _report(findings).data
        assert data["overall_level"] == LEVEL_CHECK_NEEDED
        assert data["summary_text"].startswith(SUMMARY_REGISTRY_UNREAD)


def test_report_never_uses_safe_word():
    """'안전'이라는 표현은 문구 어디에도 쓰지 않는다(D-22)."""
    texts = [
        *SUMMARY_TEMPLATES.values(),
        SUMMARY_REGISTRY_UNREAD,
        *NOTICE_TEXTS.values(),
        *LEVEL_LABELS.values(),
        json.dumps(
            _report([AUCTION_NONE, USE_UNKNOWN], sale_price=NO_PRICE).data, ensure_ascii=False
        ),
    ]

    assert all("안전" not in text for text in texts)


# ---------------------------------------------------------------------------
# 기본 정보, 고정 항목, 고지
# ---------------------------------------------------------------------------


def test_report_keeps_basic_info_and_sale_price():
    data = _report([MORTGAGE]).data

    assert (data["address"], data["dong"], data["ho"]) == (
        "서울특별시 마포구 월드컵로 999",
        "101동",
        "1203",
    )
    assert data["deposit_krw"] == 300_000_000
    assert (data["issued_date"], data["issued_date_warning"]) == ("2026-12-20", False)
    assert data["sale_price"] == {
        "amount_krw": 500_000_000,
        "basis": BASIS_TRADE_MEDIAN,
        "scope": SCOPE_SAME_DONG,
        "trade_count": 4,
        "area_adjusted": True,
        "latest_deal_date": "2026-11-03",
    }
    assert data["analyzed_at"] == "2026-12-27T05:30:00Z"


def test_report_always_has_unchecked_items_and_building_notes():
    """등기부만으로 확인할 수 없는 항목 4개는 결과와 상관없이 넣는다(REQ-044)."""
    data = _report([AUCTION_NONE], notes=("MULTI_TENANT",)).data

    assert data["unchecked_items"] == list(UNCHECKED_ITEMS)
    assert data["building_notes"] == ["MULTI_TENANT"]


def test_report_notices_when_all_fine():
    """항상 넣는 고지 3개. 판단 자료에 건축물대장·실거래도 적는다."""
    notices = _report([AUCTION_NONE]).data["notices"]

    assert _codes(notices) == ["AI_REFERENCE_ONLY", "DATA_SOURCES", "ORIGINAL_NOT_STORED"]
    assert (
        notices[1]["text"]
        == "이 결과는 등기부등본과 건축물대장, 매매 실거래 자료로 판단한 것입니다."
    )


def test_report_notices_when_issued_old_and_no_sale_price():
    """발급 1개월 초과와 시세 없음이면 고지를 더한다."""
    data = _report([AUCTION_NONE], sale_price=NO_PRICE, fields=_fields("2026-11-26")).data

    assert data["issued_date_warning"] is True
    assert _codes(data["notices"])[3:] == ["ISSUED_DATE_OLD", "SALE_PRICE_UNAVAILABLE"]


@pytest.mark.parametrize(
    ("analyzed_at", "warning"),
    [
        # 한국 시간 12-27이면 기준일은 11-27. 11-26 발급은 1개월 초과
        (ANALYZED_AT, True),
        # UTC로는 12-26 밤이지만 한국 시간으로는 12-27이다
        (datetime(2026, 12, 26, 16, 0, tzinfo=UTC), True),
        # 한국 시간 12-26이면 기준일은 11-26. 같은 날 발급은 경고 없음
        (datetime(2026, 12, 26, 14, 0, tzinfo=UTC), False),
    ],
)
def test_report_issued_warning_uses_korea_date(analyzed_at, warning):
    data = _report([AUCTION_NONE], fields=_fields("2026-11-26"), analyzed_at=analyzed_at).data

    assert data["issued_date_warning"] is warning


@pytest.mark.parametrize("value", [None, "", "2026/12/20", 20261220])
def test_report_issued_date_is_none_when_unreadable(value):
    data = _report([AUCTION_NONE], fields=_fields(value)).data

    assert (data["issued_date"], data["issued_date_warning"]) == (None, False)


# ---------------------------------------------------------------------------
# ToolResult 형식
# ---------------------------------------------------------------------------


def test_report_sets_tool_result_versions():
    result = _report([MORTGAGE])

    assert result.status == "OK"
    assert (result.missing_fields, result.warnings, result.assumptions) == ([], [], [])
    assert result.basis.evaluation_date == date(2026, 12, 27)
    assert result.rule_version == RULE_VERSION
    assert result.data_version == "sale:2026-12-26"


def test_report_data_version_is_none_without_sale_price():
    assert _report([AUCTION_NONE], sale_price=NO_PRICE).data_version is None


def test_report_dumps_to_json_for_storage():
    """analysis_results.output으로 저장할 수 있게 JSON으로 바뀐다."""
    dumped = _report([MORTGAGE, USE_UNKNOWN]).model_dump(mode="json")

    assert json.loads(json.dumps(dumped)) == dumped
    assert dumped["data"]["findings"][0]["code"] == "MORTGAGE"


def test_report_keeps_timezone_of_analyzed_at():
    """다른 시간대로 받아도 같은 시각이면 같은 보고서가 나온다."""
    kst = timezone(timedelta(hours=9))
    same_moment = ANALYZED_AT.astimezone(kst)

    assert _report([MORTGAGE], analyzed_at=same_moment) == _report([MORTGAGE])


def test_report_rejects_naive_analyzed_at():
    with pytest.raises(ValueError):
        _report([MORTGAGE], analyzed_at=datetime(2026, 12, 27, 14, 30))
