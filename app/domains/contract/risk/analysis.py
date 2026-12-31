"""위험분석 실행: 확인한 등기부 값으로 판정하고 보고서와 저장할 값을 만든다. (ai #63, 담당: 화영)

"분석 진행"을 누르면 document/service.py가 부른다. 판정은 모두 규칙이고 LLM을 쓰지 않는다(NFR-014).

순서 (설계서 7·8절)
    1. 건축물대장으로 건물·호실 확정      building_resolver.resolve_building
    2. 매매 시세 산정                     sale_price.estimate_sale_price
    3. 등기부 항목 8개 판정               risk_rules.judge_registry
    4. 보증금 비율 판정                   deposit_ratio.judge_deposit_ratio
    5. 건축물 용도·등기부 주소 일치 판정  building_checks.check_building
    6. 보고서와 카드                      report.build_report, report_card.build_risk_report_card

외부 자료를 못 가져와도 분석을 멈추지 않는다. 못 찾은 항목만 확인 불가(UNKNOWN)가 된다.
저장할 값의 개인 이름은 모두 가린다(설계서 11.1절). 주소·이름은 로그에 남기지 않는다(NFR-017).
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_sessionmaker
from app.domains.contract.building.address_api import extract_address_info
from app.domains.contract.building.building_analyzer import to_sale_target
from app.domains.contract.building.building_checks import check_building
from app.domains.contract.building.building_resolver import (
    STATUS_ERROR,
    ResolveResult,
    resolve_building,
)
from app.domains.contract.document.fields import LIST_KEYS, SOURCE_USER
from app.domains.contract.risk.deposit_ratio import judge_deposit_ratio, mortgage_claim_total
from app.domains.contract.risk.masking import mask_holder, strip_unit
from app.domains.contract.risk.report import build_report
from app.domains.contract.risk.report_card import build_risk_report_card
from app.domains.contract.risk.risk_rules import judge_registry
from app.domains.contract.risk.sale_price import KST, SalePrice, estimate_sale_price

logger = logging.getLogger(__name__)

TOOL_NAME = "analyze_risk"  # analysis_results.tool (공통 Tool 계약 7.3절 저장 이름)

# 건축물대장 조회 전체의 제한 시간. 호실이 많은 단지는 여러 쪽을 읽어서 오래 걸릴 수 있다
BUILDING_TIMEOUT_SEC = 60.0


@dataclass(frozen=True)
class RiskAnalysisResult:
    """분석 결과. Spring 실행 완료 보고에 넣을 세 부분이다.

    resultId와 componentId는 부르는 쪽이 붙인다.
    """

    # results[]의 한 항목 => 입력값, 보고서 전체 => analysis_results 테이블에 저장
    result: dict[str, Any]
    # riskAnalysis (risk_analyses, 이력 목록)
    risk_analysis: dict[str, Any]
    # components[]의 한 항목 (RiskReportCard). 대화에서 시작했을 때만 보낸다
    card: dict[str, Any]


async def _resolve(upload: dict[str, Any]) -> ResolveResult:
    """건축물대장에서 계약할 건물·호실을 찾는다. 너무 오래 걸리면 조회 실패로 본다."""
    code = upload["addressCode"]
    address = extract_address_info(
        {
            "admCd": code["admCd"],
            "mtYn": code["mtYn"],
            "lnbrMnnm": code["bun"],
            "lnbrSlno": code["ji"],
        }
    )
    try:
        async with asyncio.timeout(BUILDING_TIMEOUT_SEC):
            return await resolve_building(address, dong=upload["dong"], ho=upload["ho"])
    except TimeoutError:
        logger.warning("건축물대장 조회 시간 초과")
        return ResolveResult(status=STATUS_ERROR)


def mask_confirmed_fields(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """이력에 남길 확인값. 등기 목록의 개인 이름을 가린다.

    editedKeys: 사용자가 고친 항목. 보고서가 사용자 확인값 기준임을 알 수 있게 한다(설계서 4.2절).
    """
    masked = []
    for item in fields:
        item = dict(item)
        if item["key"] in LIST_KEYS and item.get("value"):
            item["value"] = [
                {**entry, "holder": mask_holder(entry.get("holder"), entry.get("holderType"))}
                for entry in item["value"]
            ]
        masked.append(item)
    edited = [item["key"] for item in fields if item.get("source") == SOURCE_USER]
    return {"fields": masked, "editedKeys": edited}


async def analyze(document: dict[str, Any], *, now: datetime | None = None) -> RiskAnalysisResult:
    """확인을 마친 문서(store의 document)로 위험분석을 한다.

    now: 분석 시각(시간대 필요). 테스트에서 고정한다.
    """
    upload, fields = document["input"], document["fields"]
    analyzed_at = now or datetime.now(UTC)
    address = strip_unit(upload["address"], upload["dong"], upload["ho"])

    resolved = await _resolve(upload)
    async with get_sessionmaker()() as session:
        sale_price = await _sale_price(session, upload, resolved, analyzed_at)

    registry = judge_registry(fields)
    ratio = judge_deposit_ratio(upload["deposit"], mortgage_claim_total(registry), sale_price)
    building = check_building(
        resolved, fields, address=address, dong=upload["dong"], ho=upload["ho"]
    )
    report = build_report(
        [*registry, ratio, *building.findings],
        building_notes=building.notes,
        registry_fields=fields,
        sale_price=sale_price,
        deposit_krw=upload["deposit"],
        address=address,
        dong=upload["dong"],
        ho=upload["ho"],
        analyzed_at=analyzed_at,
    ).model_dump(mode="json")
    logger.info("위험분석 완료 documentId=%s building=%s", document["documentId"], resolved.status)
    return _to_saved(document, report, address)


async def _sale_price(
    session: AsyncSession, upload: dict[str, Any], resolved: ResolveResult, analyzed_at: datetime
) -> SalePrice:
    return await estimate_sale_price(
        session,
        address_code=upload["addressCode"],
        target=to_sale_target(resolved),
        today=analyzed_at.astimezone(KST).date(),
    )


def _to_saved(document: dict[str, Any], report: dict[str, Any], address: str) -> RiskAnalysisResult:
    """보고서를 Spring에 저장할 모양으로 만든다(backend ResultPayload·RiskAnalysisPayload)."""
    # 업로드할 때 입력한 주소, 보증금
    upload = document["input"]
    # 보고서를 화면 카드용으로 바꾼 것 (호수 가림)
    card = build_risk_report_card(report)
    props = card["props"]
    # 위험 신호, 확인 필요, 확인 불가 개수
    counts = props["counts"]
    # 이름을 가린 등기부 값
    confirmed = mask_confirmed_fields(document["fields"])
    # analysis_results 테이블로 들어갈 데이터
    result = {
        # 어떤 기능의 결과인지(analysis_results에는 지역추천·정책 결과도 같이 저장된다)
        "tool": TOOL_NAME,
        # 계산 입력 전체
        "input": {
            "documentId": document["documentId"],
            "address": address,
            "dong": upload["dong"],
            "ho": upload["ho"],
            "addressCode": upload["addressCode"],
            "depositKrw": upload["deposit"],
            "confirmedData": confirmed,
        },
        "output": report,
        # 어떤 판정 규칙과 시세 자료로 분석했는지
        "ruleVersion": report["rule_version"],
        "dataVersion": report["data_version"],
    }
    # 이력 목록에 보여줄 요약 데이터
    risk_analysis = {
        "addressMasked": props["addressMasked"][:200],  # Spring 최대 길이
        "deposit": props["depositKrw"],
        "issuedDate": props["issuedDate"],
        "overallLevel": props["overallLevel"],
        "signalCount": counts["signal"],
        "checkCount": counts["checkNeeded"],
        "unknownCount": counts["unknown"],
        "confirmedData": confirmed,
    }
    return RiskAnalysisResult(result, risk_analysis, card)
