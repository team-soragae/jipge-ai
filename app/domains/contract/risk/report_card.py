"""RiskReportCard Card Adapter. (ai #65, 담당: 화영)

위험분석 보고서(report.build_report() 결과를 저장한 ToolResult)로 결과 카드를 만든다.
LLM을 쓰지 않는다. 같은 입력이면 항상 같은 카드가 나온다(D-34, NFR-014).
componentId·resultId·supersedes는 여기서 만들지 않는다. 실행 완료 보고를 만드는 쪽이 붙인다.

카드에 넣을 필드는 하나씩 적는다(allowlist, 공통 계약 7.1절, 설계서 9.2절).
보고서에 있어도 여기 적지 않은 값(주소 원문, 동·호 원문, 요약 문장, 건축물 참고 안내,
rule_version·data_version)은 카드로 나가지 않는다.

위치: 도메인 안에 둔다. 위험분석 실행(분석 진행)은 Agent 턴이 아니라 contract 도메인에서 돌고,
도메인은 app/agent를 import할 수 없다(의존 방향 agent → tools → domains, AGENTS.md 3절).
설계서 9.4절도 위험분석 작업자가 Card Adapter로 카드를 만들어 보낸다고 정한다.
"""

from datetime import datetime
from typing import Any

from app.domains.contract.risk.masking import mask_address_for_card, mask_address_for_summary
from app.domains.contract.risk.report import LEVEL_LABELS
from app.domains.contract.risk.sale_price import KST

CARD_TYPE = "RiskReportCard"
CARD_SCHEMA_VERSION = 1  # 카드 props 형식 버전 (공통 계약 7.4절). 호환되지 않게 바꾸면 올린다

# fallbackText (설계서 9.3절). 건물번호 이하 주소, 이름, 금액, 고유번호를 넣지 않는다
FALLBACK_TEMPLATE = (
    "{area}등기부 분석({month}/{day}): {label} - "
    "위험 신호 {signal}건, 확인 필요 {check_needed}건, 확인 불가 {unknown}건"
)


def _finding_props(finding: dict[str, Any]) -> dict[str, Any]:
    """보고서에 저장된 항목 하나(snake_case dict)를 카드에 넣을 모양(camelCase dict)으로 변경

    항목 하나를 카드용 camelCase dict로 옮긴다. values·actionKey는 있을 때만 넣는다.
    """
    props: dict[str, Any] = {
        "code": finding["code"],
        "level": finding["level"],
        "reasonCode": finding["reason_code"],
        "evidence": [
            {
                "section": e["section"],
                "rankNo": e["rank_no"],
                "registeredAt": e["registered_at"],
                "holderMasked": e["holder_masked"],
            }
            for e in finding["evidence"]
        ],
    }
    if finding["values"] is not None:
        props["values"] = finding["values"]  # 판정 단계에서 이미 camelCase 키로 만든 값
    if finding["action_key"] is not None:
        props["actionKey"] = finding["action_key"]
    return props


def fallback_text(data: dict[str, Any]) -> str:
    """카드 요약 문장 (설계서 9.3절). 0건이어도 세 개수를 모두 적는다.

    주소는 시군구와 도로명만 쓴다. 찾지 못하면 주소 없이 쓴다.
    날짜는 분석 시각의 한국 날짜(M/D)다.

    Raises:
        KeyError, ValueError: data가 build_report()의 data 형식이 아닐 때.
    """
    area = mask_address_for_summary(data["address"])
    analyzed_on = datetime.fromisoformat(data["analyzed_at"]).astimezone(KST)
    counts = data["counts"]
    return FALLBACK_TEMPLATE.format(
        area=f"{area} " if area else "",
        month=analyzed_on.month,
        day=analyzed_on.day,
        label=LEVEL_LABELS[data["overall_level"]],
        signal=counts["signal"],
        check_needed=counts["check_needed"],
        unknown=counts["unknown"],
    )


def build_risk_report_card(result: dict[str, Any]) -> dict[str, Any]:
    """위험분석 ToolResult(저장 형식 dict)로 RiskReportCard를 만든다.

    result: build_report() 결과를 model_dump(mode="json")한 값. analysis_results.output과 같다.

    Raises:
        KeyError, ValueError: result가 build_report() 결과 형식이 아닐 때.
            형식이 틀린 값을 카드로 내보내지 않으려고 기본값으로 채우지 않는다(공통 계약 7.1절).
    """
    data = result["data"]
    counts = data["counts"]
    sale_price = data["sale_price"]
    props = {
        "overallLevel": data["overall_level"],
        "counts": {
            "signal": counts["signal"],
            "checkNeeded": counts["check_needed"],
            "unknown": counts["unknown"],
        },
        "addressMasked": mask_address_for_card(data["address"], data["dong"], data["ho"]),
        "depositKrw": data["deposit_krw"],
        "issuedDate": data["issued_date"],
        "issuedDateWarning": data["issued_date_warning"],
        "salePrice": {"amountKrw": sale_price["amount_krw"], "basis": sale_price["basis"]},
        "findings": [_finding_props(f) for f in data["findings"]],
        "uncheckedItems": data["unchecked_items"],
        "notices": [{"code": n["code"], "text": n["text"]} for n in data["notices"]],
        "analyzedAt": data["analyzed_at"],
    }
    return {
        "type": CARD_TYPE,
        "schemaVersion": CARD_SCHEMA_VERSION,
        "props": props,
        "fallbackText": fallback_text(data),
    }
