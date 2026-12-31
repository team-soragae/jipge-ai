"""위험분석 보고서 조립. (ai #65, 담당: 화영)

판정 결과(등기부 8개, 보증금 비율, 건축물 확인 2개)를 모아 위험분석 실행 결과를 만든다.
결과는 공통 ToolResult 형식이고, analysis_results(tool = analyze_risk)의 output으로 저장한다.
결과 카드(RiskReportCard)는 이 결과로 report_card.py가 만든다(설계서 9.2절).

LLM 없이 규칙으로만 만든다(NFR-014). 같은 입력이면 항상 같은 보고서가 나온다.
"안전"이라는 표현은 문구 어디에도 쓰지 않는다(D-22, 설계서 7.3절).

보고서 구성 (설계서 8.1절)
    1 요약          전체 등급, 항목 결과별 개수, 요약 문장(8.2절)
    2 기본 정보     주소(원문), 보증금, 발급일과 1개월 초과 경고, 분석 시각
    3 항목별 결과   SIGNAL → CHECK_NEEDED → UNKNOWN → NO_SIGNAL 순서. 결과, 근거, 권장 확인 조치
    4 보증금 비율   시세와 시세 기준(DEPOSIT_RATIO 항목 values에 계산 값이 있다)
    5 등기부만으로 확인할 수 없는 항목   고정 4개(REQ-044) + 건축물 참고 안내(7.2.4절)
    6 고지          9.5절 고지 문구

호출 흐름
    build_report(findings, building_notes=, registry_fields=, sale_price=, ...) → ToolResult
     ├─ aggregate(findings)          전체 등급과 개수 (risk_rules)
     ├─ summary_text(summary)        요약 문장 (8.2절)
     ├─ _finding_data(finding)       항목 하나를 저장 형식(dict)으로
     └─ _notices(...)                고지 목록 (9.5절)
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from app.domains.contract.document.fields import issued_date_warning
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    RULE_VERSION,
    Finding,
    RiskSummary,
    aggregate,
)
from app.domains.contract.risk.sale_price import BASIS_UNAVAILABLE, KST, SalePrice
from app.schemas.tool_result import ResultBasis, ToolResult, ToolResultStatus

# 항목별 결과 순서 (설계서 8.1절). 같은 결과끼리는 들어온 순서를 지킨다
LEVEL_ORDER = {LEVEL_SIGNAL: 0, LEVEL_CHECK_NEEDED: 1, LEVEL_UNKNOWN: 2, LEVEL_NO_SIGNAL: 3}

# 전체 등급 화면 문구 (설계서 7.3절). 문구는 이 표에서만 가져온다
LEVEL_LABELS = {
    LEVEL_NO_SIGNAL: "위험 신호 없음",
    LEVEL_CHECK_NEEDED: "확인 필요",
    LEVEL_SIGNAL: "위험 신호 있음",
}

# 등기부만으로 확인할 수 없는 항목. 결과와 상관없이 항상 넣는다 (REQ-044, 설계서 8.1절)
UNCHECKED_ITEMS = ("SENIOR_TENANT", "TAX_ARREARS", "ILLEGAL_BUILDING", "OWNER_IDENTITY")

# 요약 문장 (설계서 8.2절). 계약 여부를 단정하지 않는다
SUMMARY_TEMPLATES = {
    LEVEL_SIGNAL: "계약 전에 반드시 확인해야 할 위험 신호가 {signal}건 있어요.",
    LEVEL_CHECK_NEEDED: (
        "위험 신호는 없지만 계약 전에 확인이 필요한 항목이 {check_needed}건 있어요."
    ),
    LEVEL_NO_SIGNAL: (
        # 등기부 말고 건축물대장도 보므로 "등기부에서"를 빼고 쓴다(설계서 8.2절 문장에서 바꿈)
        '위험 신호를 찾지 못했어요. 아래 "등기부만으로 확인할 수 없는 항목"은 따로 확인해 주세요.'
    ),
}
# 등기부를 다 읽지 못했을 때. "위험 신호는 없지만"이라고 말할 수 없다
SUMMARY_REGISTRY_UNREAD = (
    "등기부에서 읽지 못한 항목이 있어 위험 신호가 없다고 볼 수 없어요. 등기부 원본을 확인해 주세요."
)
SUMMARY_UNKNOWN_SUFFIX = " 확인하지 못한 항목이 {unknown}건 있어요."  # 확인 불가가 있으면 붙인다

# 고지 (설계서 9.5절)
NOTICE_AI_REFERENCE_ONLY = "AI_REFERENCE_ONLY"
NOTICE_DATA_SOURCES = "DATA_SOURCES"
NOTICE_ORIGINAL_NOT_STORED = "ORIGINAL_NOT_STORED"
NOTICE_ISSUED_DATE_OLD = "ISSUED_DATE_OLD"
NOTICE_SALE_PRICE_UNAVAILABLE = "SALE_PRICE_UNAVAILABLE"
NOTICE_TEXTS = {
    NOTICE_AI_REFERENCE_ONLY: "AI 답변은 참고용이며 법률·금융 전문 판단을 대신하지 않습니다.",
    # 판단 자료. 등기부 말고도 건축물대장(용도·주소)과 실거래 시세를 쓰므로 모두 적는다
    # 예전 이름 REGISTRY_ONLY(등기부만)는 뜻이 맞지 않아 바꿨다(ai #65)
    NOTICE_DATA_SOURCES: "이 결과는 등기부등본과 건축물대장, 매매 실거래 자료로 판단한 것입니다.",
    NOTICE_ORIGINAL_NOT_STORED: "원본 서류는 보관하지 않습니다.",
    NOTICE_ISSUED_DATE_OLD: (
        "발급한 지 1개월이 지난 등기부예요. 최신 등기부로 확인하는 것을 권장해요."
    ),
    NOTICE_SALE_PRICE_UNAVAILABLE: (
        "이 주소의 매매 시세를 찾지 못해 보증금 비율 항목은 판정하지 못했어요."
    ),
}
# 항상 넣는 고지. 나머지는 조건이 맞을 때만 넣는다
ALWAYS_NOTICES = (NOTICE_AI_REFERENCE_ONLY, NOTICE_DATA_SOURCES, NOTICE_ORIGINAL_NOT_STORED)

ISSUED_DATE_KEY = "issuedDate"  # 등기부 추출값 fields[].key (설계서 4.1절)


def summary_text(summary: RiskSummary) -> str:
    """요약 문장 (설계서 8.2절). 확인 불가 항목이 있으면 개수 문장을 뒤에 붙인다."""
    counts = summary.counts
    numbers = {
        "signal": counts.signal,
        "check_needed": counts.check_needed,
        "unknown": counts.unknown,
    }
    if summary.registry_unread and summary.overall_level == LEVEL_CHECK_NEEDED:
        text = SUMMARY_REGISTRY_UNREAD
    else:
        text = SUMMARY_TEMPLATES[summary.overall_level].format(**numbers)
    if counts.unknown > 0:
        text += SUMMARY_UNKNOWN_SUFFIX.format(**numbers)
    return text


def _finding_data(finding: Finding) -> dict[str, Any]:
    """항목 결과 하나를 저장 형식으로 옮긴다. 값은 바꾸지 않는다."""
    return {
        "code": finding.code,
        "level": finding.level,
        "reason_code": finding.reason_code,
        "evidence": [
            {
                "section": e.section,
                "rank_no": e.rank_no,
                "registered_at": e.registered_at,
                "holder_masked": e.holder_masked,  # 판정 단계에서 이미 마스킹했다
            }
            for e in finding.evidence
        ],
        # 판정 결과(Finding)의 dict를 같이 쓰지 않게 복사한다. 보고서를 고쳐도 판정 값은 그대로다
        "values": dict(finding.values) if finding.values is not None else None,
        "action_key": finding.action_key,
    }


def _issued_date(registry_fields: list[dict[str, Any]]) -> str | None:
    """등기부 발급일(YYYY-MM-DD). 없거나 날짜 형식이 아니면 None."""
    item = next((f for f in registry_fields if f.get("key") == ISSUED_DATE_KEY), None)
    value = item.get("value") if item else None
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _notices(*, issued_old: bool, sale_price: SalePrice) -> list[dict[str, str]]:
    """고지 목록 (설계서 9.5절). 항상 넣는 3개 + 조건이 맞을 때만(2개)."""
    codes = list(ALWAYS_NOTICES)
    if issued_old:
        codes.append(NOTICE_ISSUED_DATE_OLD)
    if sale_price.basis == BASIS_UNAVAILABLE:
        codes.append(NOTICE_SALE_PRICE_UNAVAILABLE)
    return [{"code": code, "text": NOTICE_TEXTS[code]} for code in codes]


def build_report(
    findings: Sequence[Finding],
    *,
    building_notes: Sequence[str],
    registry_fields: list[dict[str, Any]],
    sale_price: SalePrice,
    deposit_krw: int,
    address: str,
    dong: str | None,
    ho: str | None,
    analyzed_at: datetime,
) -> ToolResult[dict[str, Any]]:
    """판정 결과를 모아 위험분석 보고서(ToolResult)를 만든다.

    findings: 항목 판정 결과 전체. judge_registry() 8개 + 보증금 비율 + 건축물 확인 2개.
    building_notes: 건축물 참고 안내 코드(building_checks의 notes). 집계에 넣지 않는다.
    registry_fields: 사용자가 확인한 등기부 추출값(fields[]). 발급일을 읽는다.
    sale_price: 보증금 비율 계산에 쓴 매매 시세. data_version과 시세 없음 고지에 쓴다.
    address, dong, ho: 업로드 입력값. 보고서 상세(본인)에 원문으로 쓰고, 카드에서는 가린다.
    analyzed_at: 분석 완료 시각. 시간대가 있어야 한다.

    Raises:
        ValueError: analyzed_at에 시간대가 없을 때. 한국 날짜를 정할 수 없다.
    """
    if analyzed_at.tzinfo is None:
        raise ValueError("analyzed_at에 시간대가 필요합니다")
    today = analyzed_at.astimezone(KST).date()

    # 전체 등급과 개수 계산
    summary = aggregate(list(findings))
    # 발급일 체크
    issued_old = issued_date_warning(registry_fields, today)
    # 판정 결과를 위험한 순서대로 정렬
    # 위험 신호 → 확인 필요 → 확인 불가 → 신호 없음. sorted는 같은 결과끼리 원래 순서를 지킨다
    ordered = sorted(findings, key=lambda f: LEVEL_ORDER[f.level])

    data: dict[str, Any] = {
        "overall_level": summary.overall_level,
        "counts": {
            "signal": summary.counts.signal,
            "check_needed": summary.counts.check_needed,
            "unknown": summary.counts.unknown,
        },
        "summary_text": summary_text(summary),
        "address": address,
        "dong": dong,
        "ho": ho,
        "deposit_krw": deposit_krw,
        "issued_date": _issued_date(registry_fields),
        "issued_date_warning": issued_old,
        "sale_price": {
            "amount_krw": sale_price.amount_krw,
            "basis": sale_price.basis,
            "scope": sale_price.scope,
            "trade_count": sale_price.trade_count,
            "area_adjusted": sale_price.area_adjusted,
            "latest_deal_date": (
                sale_price.latest_deal_date.isoformat() if sale_price.latest_deal_date else None
            ),
        },
        "findings": [_finding_data(f) for f in ordered],
        "unchecked_items": list(UNCHECKED_ITEMS),
        "building_notes": list(building_notes),
        "notices": _notices(issued_old=issued_old, sale_price=sale_price),
        "analyzed_at": analyzed_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
    return ToolResult[dict[str, Any]](
        status=ToolResultStatus.OK,
        data=data,
        missing_fields=[],
        warnings=[],
        assumptions=[],
        basis=ResultBasis(evaluation_date=today),
        rule_version=RULE_VERSION,
        # 시세 없음이면 None. 저장할 때 NOT_APPLICABLE로 바꾼다(공통 계약 7.4절)
        data_version=sale_price.data_version,
    )
