"""위험분석 실행 테스트 (ai #63). 모든 값은 합성 데이터다. 외부 API·DB는 가짜로 바꾼다."""

import asyncio
import json
from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.domains.contract.building.address_api import AddressInfo
from app.domains.contract.building.building_resolver import (
    APARTMENT,
    DONG_MATCHED,
    HO_MATCHED,
    STATUS_ERROR,
    STATUS_OK,
    ResolveResult,
    resolve_building,
)
from app.domains.contract.risk import analysis
from app.domains.contract.risk.sale_price import (
    BASIS_TRADE_MEDIAN,
    SCOPE_SAME_BUILDING,
    UNAVAILABLE,
    SalePrice,
)
from app.schemas.tool_result import ToolResult

NOW = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)  # 한국 날짜로는 12월 30일
PRICE = SalePrice(
    amount_krw=500_000_000,
    basis=BASIS_TRADE_MEDIAN,
    scope=SCOPE_SAME_BUILDING,
    trade_count=5,
)
RESOLVED = ResolveResult(
    status=STATUS_OK,
    building_type=APARTMENT,
    is_collective=True,
    building={"purpose": {"name": "공동주택", "etc": "아파트"}},
    unit={"purposes": [{"name": "아파트", "etc": None}], "exclusive_area": 59.9},
    dong_input="101",
    ho_input="1203",
    dong_check=DONG_MATCHED,
    ho_check=HO_MATCHED,
)


def _field(key: str, value: Any, source: str = "PDF_TEXT") -> dict[str, Any]:
    status = "EDITED" if source == "USER" else "EXTRACTED"
    return {"key": key, "value": value, "source": source, "status": status}


def _entry(holder: str, holder_type: str, **extra: Any) -> dict[str, Any]:
    return {
        "rankNo": "1",
        "registeredAt": "2021-03-02",
        "holder": holder,
        "holderType": holder_type,
        **extra,
    }


@pytest.fixture
def document() -> dict[str, Any]:
    """확인을 마친 문서. 화면처럼 표시용 주소에 동·호가 붙어 있다."""
    empty = (
        "provisionalSeizures",
        "seizures",
        "auctions",
        "trusts",
        "provisionalRegistrations",
        "jeonseRights",
        "leaseRegistrations",
    )
    mortgage = _entry("○○은행", "CORPORATION", maxClaimKrw=240_000_000)
    return {
        "documentId": "doc_test",
        "input": {
            "address": "서울 마포구 월드컵로 999 ○○아파트 101동 1203호",
            "deposit": 300_000_000,
            "addressCode": {"admCd": "1144012700", "mtYn": "0", "bun": "0999", "ji": "0001"},
            "dong": "101",
            "ho": "1203",
        },
        "fields": [
            _field("issuedDate", "2026-12-15", source="USER"),
            _field("address", "서울 마포구 월드컵로 999, ○○아파트 101동 1203호"),
            _field("owners", [_entry("홍길동", "PERSON")]),
            _field("mortgages", [mortgage]),
            *(_field(key, []) for key in empty),
        ],
    }


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """건축물대장·시세를 가짜로 바꾸고 넘겨받은 값을 모은다. 돌려줄 값은 테스트에서 바꾼다."""
    box: dict[str, Any] = {"resolved": RESOLVED, "price": PRICE}

    async def resolve(address: AddressInfo, *, dong: str, ho: str) -> ResolveResult:
        box["address"], box["unit"] = address, (dong, ho)
        return box["resolved"]

    async def estimate(session: Any, *, address_code: Any, target: Any, today: date) -> SalePrice:
        box["target"], box["today"] = target, today
        return box["price"]

    monkeypatch.setattr(analysis, "resolve_building", resolve)
    monkeypatch.setattr(analysis, "estimate_sale_price", estimate)
    return box


def _levels(output: dict[str, Any]) -> dict[str, str]:
    return {f["code"]: f["level"] for f in output["data"]["findings"]}


@pytest.mark.anyio
async def test_analyze_judges_every_item(document, outside):
    analyzed = await analysis.analyze(document, now=NOW)
    output = analyzed.result["output"]

    assert analyzed.result["tool"] == "analyze_risk"
    # 등기부 8개 + 보증금 비율 + 용도 + 주소 일치
    assert len(output["data"]["findings"]) == 11
    levels = _levels(output)
    # (채권최고액 2.4억 + 보증금 3억) / 시세 5억 = 108%
    assert levels["DEPOSIT_RATIO"] == "SIGNAL"
    assert levels["BUILDING_USE"] == "NO_SIGNAL"
    assert output["data"]["overall_level"] == "SIGNAL"


@pytest.mark.anyio
async def test_analyze_passes_upload_values_to_lookups(document, outside):
    await analysis.analyze(document, now=NOW)

    address = outside["address"]
    assert (address.sigungu_cd, address.bjdong_cd) == ("11440", "12700")
    assert address.pnu == "1144012700109990001"
    assert outside["unit"] == ("101", "1203")
    assert outside["target"].area == 59.9
    assert outside["today"] == date(2026, 12, 30)  # 한국 날짜 기준


@pytest.mark.anyio
async def test_saved_values_hide_person_names(document, outside):
    """개인 이름은 input·output·confirmedData 어디에도 그대로 남지 않는다. 법인은 그대로다."""
    analyzed = await analysis.analyze(document, now=NOW)

    saved = json.dumps([analyzed.result, analyzed.risk_analysis], ensure_ascii=False)
    assert "홍길동" not in saved
    assert "홍*동" in saved
    assert "○○은행" in saved
    # 저장할 값만 가리고 원래 문서는 그대로 둔다
    assert document["fields"][2]["value"][0]["holder"] == "홍길동"


@pytest.mark.anyio
async def test_history_hides_ho_and_marks_edited(document, outside):
    analyzed = await analysis.analyze(document, now=NOW)

    summary = analyzed.risk_analysis
    assert summary["addressMasked"] == "서울 마포구 월드컵로 999 ○○아파트, 101동 ****호"
    assert (summary["deposit"], summary["issuedDate"]) == (300_000_000, "2026-12-15")
    assert summary["confirmedData"]["editedKeys"] == ["issuedDate"]
    assert summary["confirmedData"] == analyzed.result["input"]["confirmedData"]


@pytest.mark.anyio
async def test_output_is_tool_result(document, outside):
    """output은 보고서(ToolResult) 그대로다. 카드 값 등 다른 필드를 섞지 않는다."""
    analyzed = await analysis.analyze(document, now=NOW)
    output = analyzed.result["output"]

    report = ToolResult[dict[str, Any]].model_validate(output)  # 정해진 필드가 아니면 실패한다
    assert analyzed.result["ruleVersion"] == report.rule_version
    assert analyzed.risk_analysis["overallLevel"] == report.data["overall_level"]
    json.dumps(analyzed.result)  # HTTP로 보낼 수 있는 값만 있다


@pytest.mark.anyio
async def test_analyze_goes_on_without_outside_data(document, outside):
    """건축물대장·시세를 못 읽어도 등기부 판정은 나온다."""
    outside["resolved"], outside["price"] = ResolveResult(status=STATUS_ERROR), UNAVAILABLE

    analyzed = await analysis.analyze(document, now=NOW)

    levels = _levels(analyzed.result["output"])
    assert levels["BUILDING_USE"] == "UNKNOWN"
    assert levels["DEPOSIT_RATIO"] == "UNKNOWN"
    assert levels["SEIZURE"] == "NO_SIGNAL"


@pytest.mark.anyio
async def test_slow_building_ledger_is_given_up(document, outside, monkeypatch):
    async def never(address: AddressInfo, *, dong: str, ho: str) -> ResolveResult:
        await asyncio.sleep(60)

    monkeypatch.setattr(analysis, "resolve_building", never)
    monkeypatch.setattr(analysis, "BUILDING_TIMEOUT_SEC", 0.01)

    analyzed = await analysis.analyze(document, now=NOW)

    assert _levels(analyzed.result["output"])["BUILDING_USE"] == "UNKNOWN"


@pytest.mark.anyio
async def test_real_resolver_works_with_upload_code(document, outside, monkeypatch):
    """건축물대장 응답만 가짜로 두고 건물·호실 확정부터 판정까지 실제 코드로 돈다."""
    responses = {
        "title": [
            {
                "mgmBldrgstPk": "T-101",
                "dongNm": "101동",
                "mainAtchGbCd": "0",
                "mainPurpsCdNm": "공동주택",
                "etcPurps": "아파트",
                "regstrGbCd": "2",
            }
        ],
        "expos": [{"mgmBldrgstPk": "U-1203", "dongNm": "101동", "hoNm": "1203호", "flrNo": "12"}],
        "expos_pubuse_area": [
            {
                "mgmBldrgstPk": "U-1203",
                "exposPubuseGbCd": "1",
                "area": "59.9",
                "mainPurpsCdNm": "아파트",
            }
        ],
    }

    async def fetcher(key: str, address: AddressInfo, **_: Any) -> list[dict[str, Any]]:
        return responses.get(key, [])

    async def resolve(address: AddressInfo, *, dong: str, ho: str) -> ResolveResult:
        return await resolve_building(address, dong=dong, ho=ho, fetcher=fetcher)

    monkeypatch.setattr(analysis, "resolve_building", resolve)

    analyzed = await analysis.analyze(document, now=NOW)

    levels = _levels(analyzed.result["output"])
    assert (levels["BUILDING_USE"], levels["ADDRESS_MATCH"]) == ("NO_SIGNAL", "NO_SIGNAL")
    assert (outside["target"].building_type, outside["target"].area) == ("APT", 59.9)
