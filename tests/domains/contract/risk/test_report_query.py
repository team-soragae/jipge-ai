"""보고서 질문용 조회(contract_get_report) 테스트. (ai #67) 모든 값은 합성 데이터다.

저장된 보고서는 손으로 적지 않고 build_report()로 만든다. 보고서 모양이 바뀌면 여기서 드러난다.
"""

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.core.exceptions import ExternalAPIError, NotFoundError
from app.domains.contract import tools
from app.domains.contract.building import building_checks, building_resolver
from app.domains.contract.risk import report_query
from app.domains.contract.risk.deposit_ratio import ACTION_KEY, judge_deposit_ratio
from app.domains.contract.risk.report import UNCHECKED_ITEMS, build_report
from app.domains.contract.risk.report_query import ReportFormatError, ReportSection
from app.domains.contract.risk.risk_rules import REGISTRY_RULES, judge_registry
from app.domains.contract.risk.sale_price import (
    BASIS_TRADE_MEDIAN,
    BASIS_UNAVAILABLE,
    SCOPE_SAME_DONG,
    SalePrice,
)
from app.tools.registry import get_tool

RESULT_ID = "res_01JEXAMPAAAAAAAAAAAAAAAAAA"
PRICE = SalePrice(
    BASIS_TRADE_MEDIAN, 690_000_000, SCOPE_SAME_DONG, 12, loaded_on=date(2026, 12, 26)
)
MORTGAGES = [
    {
        "rankNo": "1",
        "registeredAt": "2021-03-02",
        "holder": "○○은행",
        "holderType": "CORPORATION",
        "maxClaimKrw": 240_000_000,
    }
]
SEIZURES = [
    {"rankNo": "4", "registeredAt": "2026-01-02", "holder": "홍길동", "holderType": "PERSON"}
]


def _saved(
    *, mortgages: Any = MORTGAGES, sale_price: SalePrice = PRICE, notes: list[str] | None = None
) -> dict[str, Any]:
    """Spring에 저장되는 모양의 보고서. 압류 1건, 근저당 1건, 가압류는 읽지 못함."""
    values = {rule.field_key: [] for rule in REGISTRY_RULES}
    values |= {"mortgages": mortgages, "seizures": SEIZURES, "provisionalSeizures": None}
    fields = [
        {"key": key, "value": value, "status": "EMPTY" if value is None else "EXTRACTED"}
        for key, value in values.items()
    ]
    findings = judge_registry(fields)
    total = next(f.values["maxClaimTotalKrw"] for f in findings if f.code == "MORTGAGE")
    return build_report(
        [*findings, judge_deposit_ratio(300_000_000, total, sale_price)],
        building_notes=notes or [],
        registry_fields=fields,
        sale_price=sale_price,
        deposit_krw=300_000_000,
        address="서울특별시 마포구 월드컵로 999",
        dong="101",
        ho="1203",
        analyzed_at=datetime(2026, 12, 31, 5, tzinfo=UTC),
    ).model_dump(mode="json")


def _input(*sections: str, **changes: Any) -> dict[str, Any]:
    return {
        "source_result_id": RESULT_ID,
        "requested_sections": list(sections),
        "auth_context": {"member_id": "7"},  # 턴의 subject.id는 문자열이다
        "execution_context": {"evaluation_date": "2026-12-31"},
        **changes,
    }


@pytest.fixture
def spring(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """가짜 Spring. response를 돌려주고 받은 요청을 requests에 모은다."""
    fake = SimpleNamespace(response=httpx.Response(200, json=_saved()), requests=[])

    def handler(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        if isinstance(fake.response, Exception):
            raise fake.response
        return fake.response

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        tools.httpx, "AsyncClient", lambda: real_client(transport=httpx.MockTransport(handler))
    )
    settings = SimpleNamespace(base_url="http://spring", worker_token=SecretStr("worker-token"))
    monkeypatch.setattr(report_query, "get_spring_settings", lambda: settings)
    return fake


async def _ask(*sections: str) -> Any:
    """등록된 Tool을 Agent처럼 부른다."""
    return await get_tool("contract_get_report").ainvoke(_input(*sections))


@pytest.mark.anyio
async def test_only_requested_finding_is_returned(spring) -> None:
    result = await _ask("FINDING:MORTGAGE")

    (finding,) = result.data.findings
    assert (finding.title, finding.level, finding.level_label) == (
        "근저당",
        "CHECK_NEEDED",
        "확인 필요",
    )
    assert finding.explanation == (
        "등기부에 말소되지 않은 근저당 등기가 1건 있습니다. 채권최고액은 모두 240,000,000원입니다."
        " 집이 경매로 넘어가고 근저당의 순위가 보증금보다 앞서면,"
        " 보증금을 다 돌려받지 못할 수 있습니다."
    )
    assert finding.evidence[0].model_dump() == {
        "section": "을구",
        "rank_no": "1",
        "registered_at": "2021-03-02",
        "holder_masked": "○○은행",
    }
    assert "실제 잔액을 확인하세요" in finding.action
    # 묻지 않은 압류는 나가지 않는다(NFR-031)
    assert "홍*동" not in result.model_dump_json()
    assert result.data.unchecked_items == []


@pytest.mark.anyio
async def test_member_and_service_token_are_sent(spring) -> None:
    """본인 보고서인지는 Spring이 확인한다. 회원 ID와 서비스 토큰을 넘긴다."""
    await _ask()

    (request,) = spring.requests
    assert request.url.path == f"/internal/v1/results/{RESULT_ID}"
    assert request.url.params["memberId"] == "7"
    assert request.headers["X-Service-Token"] == "worker-token"
    assert request.extensions["timeout"]["read"] == 2.0


@pytest.mark.anyio
async def test_all_problems_are_returned_without_section(spring) -> None:
    """ "이 집 왜 위험해?"처럼 전체를 물으면 문제가 된 항목을 모두 준다."""
    result = await _ask()

    saved = _saved()
    assert [(f.code, f.level) for f in result.data.findings] == [
        ("SEIZURE", "SIGNAL"),
        ("MORTGAGE", "CHECK_NEEDED"),
        ("DEPOSIT_RATIO", "CHECK_NEEDED"),
        ("PROVISIONAL_SEIZURE", "UNKNOWN"),
    ]
    assert len(result.data.unchecked_items) == len(UNCHECKED_ITEMS)
    assert result.data.overall_level_label == "위험 신호 있음"
    assert "AI 답변은 참고용이며" in result.data.notices[0]
    # 버전은 보고서를 만들 때의 값이다
    assert result.rule_version == saved["rule_version"]
    assert result.data_version == saved["data_version"]


def test_summary_names_items_by_level() -> None:
    """고르지 않아도 없는 항목을 알 수 있다. 읽지 못한 항목(가압류)은 넣지 않는다."""
    saved = _saved()
    data = _answer(saved, "SUMMARY")

    assert data.summary.startswith(
        saved["data"]["summary_text"]
        + " 위험 신호가 있는 항목: 압류. 확인이 필요한 항목: 근저당, 보증금 비율."
        " 위험 신호가 없는 항목: 경매개시결정, 가등기, 임차권등기, 신탁, 전세권."
    )
    assert data.findings == [] and data.unchecked_items == []


def test_report_without_problem_has_no_findings() -> None:
    """모든 항목에 위험 신호가 없어도 확인할 수 없는 항목은 알려 준다."""
    saved = _saved()
    for finding in saved["data"]["findings"]:
        finding |= {"level": "NO_SIGNAL", "evidence": []}

    data = _answer(saved)
    assert data.findings == []
    assert len(data.unchecked_items) == len(UNCHECKED_ITEMS)


@pytest.mark.anyio
async def test_address_and_name_are_masked(spring) -> None:
    text = (await _ask(*ReportSection)).model_dump_json()

    assert "마포구 월드컵로" in text
    for private in ("999", "1203", "101", "홍길동"):
        assert private not in text


@pytest.mark.anyio
async def test_deposit_ratio_explains_calculation(spring) -> None:
    result = await _ask("DEPOSIT_RATIO")

    (finding,) = result.data.findings
    assert finding.explanation == (
        "(근저당 채권최고액 240,000,000원 + 보증금 300,000,000원)"
        " ÷ 매매 시세 690,000,000원 = 78.3%(반올림)입니다."
        " 시세는 같은 동 실거래 12건의 중앙값입니다."
        " 70% 이상이면 확인 필요, 80% 이상이면 위험 신호입니다."
    )


def _answer(output: Any, *sections: str) -> Any:
    req = report_query.ReportQueryRequest.model_validate(_input(*sections))
    return report_query.build_answer(output, req).data


def test_old_report_does_not_show_current_thresholds() -> None:
    """기준값은 규칙 버전마다 다를 수 있다. 예전 보고서에 지금 기준을 붙이지 않는다."""
    old = {**_saved(), "rule_version": "risk-rules-old"}

    (finding,) = _answer(old, "DEPOSIT_RATIO").findings
    assert "78.3%" in finding.explanation
    assert "70% 이상" not in finding.explanation


def test_unread_is_not_explained_as_none() -> None:
    (unread, none) = sorted(
        _answer(_saved(), "FINDING:PROVISIONAL_SEIZURE", "FINDING:AUCTION").findings,
        key=lambda f: f.level != "UNKNOWN",
    )

    assert unread.level_label == "확인 불가"
    assert "읽지 못해" in unread.explanation
    assert none.explanation == "등기부에 말소되지 않은 경매개시결정 등기가 없습니다."


def test_unknown_amounts_are_not_shown_as_zero() -> None:
    unknown = [{**MORTGAGES[0], "maxClaimKrw": None}]
    saved = _saved(mortgages=unknown, sale_price=SalePrice(BASIS_UNAVAILABLE))

    mortgage, ratio = (
        _answer(saved, section).findings[0] for section in ("FINDING:MORTGAGE", "DEPOSIT_RATIO")
    )
    assert "합계는 알 수 없습니다" in mortgage.explanation
    assert ratio.explanation.startswith("매매 시세를 찾지 못해 비율을 계산하지 못했습니다.")


def test_building_use_shows_checked_use() -> None:
    """주거용이 아니라고만 하지 않고 대장에서 확인한 용도를 함께 알려 준다."""
    saved = _saved()
    saved["data"]["findings"].append(
        {
            "code": "BUILDING_USE",
            "level": "CHECK_NEEDED",
            "reason_code": "CONTRACT_BUILDING_USE_NON_RESIDENTIAL",
            "evidence": [],
            "values": {
                "buildingType": building_resolver.NON_RESIDENTIAL,
                "useTypes": [building_resolver.NON_RESIDENTIAL],
            },
            "action_key": "CHECK_RESIDENTIAL_USE",
        }
    )

    (finding,) = _answer(saved, "FINDING:BUILDING_USE").findings
    assert finding.explanation == (
        "건축물대장의 용도가 주거용이 아닙니다. 확인한 용도: 비주거(근린생활시설 등)"
    )


def _with_address(saved: dict[str, Any], level: str) -> dict[str, Any]:
    """보고서에 등기부 주소 일치 항목을 넣는다."""
    different = level == "SIGNAL"
    saved["data"]["findings"].append(
        {
            "code": building_checks.ADDRESS_CODE,
            "level": level,
            "reason_code": "CONTRACT_ADDRESS_MATCH_" + ("DIFFERENT" if different else "UNREADABLE"),
            "evidence": [],
            "values": None,
            "action_key": building_checks.ADDRESS_ACTION_KEY if different else None,
        }
    )
    return saved


@pytest.mark.parametrize(
    ("level", "price", "warned"),
    [
        ("SIGNAL", PRICE, True),
        ("UNKNOWN", PRICE, False),
        ("SIGNAL", SalePrice(BASIS_UNAVAILABLE), False),  # 계산하지 못한 비율
    ],
)
def test_ratio_is_marked_inaccurate_when_address_differs(level, price, warned) -> None:
    """근저당은 등기부, 시세는 입력한 주소 기준이라 주소가 다르면 비율이 정확하지 않다."""
    saved = _with_address(_saved(sale_price=price), level)

    ratio = next(f for f in _answer(saved, "DEPOSIT_RATIO").findings if f.code == "DEPOSIT_RATIO")
    assert ("정확하지 않은 결과" in ratio.explanation) is warned


@pytest.mark.parametrize("section", ["FINDING:MORTGAGE", "FINDING:AUCTION"])
@pytest.mark.parametrize(("level", "warned"), [("SIGNAL", True), ("UNKNOWN", False)])
def test_registry_finding_says_other_house_when_address_differs(section, level, warned) -> None:
    """있는 등기(근저당)도 없는 등기(경매)도 다른 집의 내용일 수 있다고 적는다."""
    saved = _with_address(_saved(), level)

    finding = next(
        f for f in _answer(saved, section).findings if f.code == section.removeprefix("FINDING:")
    )
    assert ("계약할 집의 내용이 아닐 수 있습니다" in finding.explanation) is warned


@pytest.mark.parametrize(("level", "included"), [("SIGNAL", True), ("UNKNOWN", False)])
@pytest.mark.parametrize("section", ["FINDING:MORTGAGE", "SUMMARY", "UNCHECKED_ITEMS"])
def test_different_address_is_always_returned(section, level, included) -> None:
    """다른 집의 등기부면 무엇을 물어도 알려 준다. 확인하지 못한 것만으로는 붙이지 않는다."""
    saved = _with_address(_saved(), level)

    codes = [f.code for f in _answer(saved, section).findings]
    assert (building_checks.ADDRESS_CODE in codes) is included


def test_different_address_has_its_own_name_in_summary() -> None:
    """ "위험 신호가 있는 항목: 등기부 주소 일치"로 읽히지 않게 한다."""
    summary = _answer(_with_address(_saved(), "SIGNAL"), "SUMMARY").summary

    assert "위험 신호가 있는 항목: 압류, 등기부 주소 불일치." in summary


def test_every_registry_finding_says_why_it_matters() -> None:
    """등기가 있으면 왜 조심해야 하는지 말하고, 없는 등기에는 붙이지 않는다."""
    assert set(report_query.RISK_TEXTS) == report_query.REGISTRY_CODES
    # 이 집에서 반드시 생길 일처럼 단정하지 않는다
    assert all("수 있습니다" in text for text in report_query.RISK_TEXTS.values())

    seizure = _answer(_saved(), "FINDING:SEIZURE").findings[0]
    auction = _answer(_saved(), "FINDING:AUCTION").findings[0]
    assert seizure.explanation.endswith(report_query.RISK_TEXTS["SEIZURE"])
    assert auction.explanation == "등기부에 말소되지 않은 경매개시결정 등기가 없습니다."


def test_summary_tells_when_and_does_not_guarantee() -> None:
    """ "언제 기준이야?", "위험 신호가 없으면 괜찮은 거야?"에 답할 내용이 늘 들어 있다."""
    saved = _saved()
    saved["data"] |= {"issued_date": "2026-12-30", "analyzed_at": "2027-01-01T23:00:00Z"}
    summary = _answer(saved, "FINDING:MORTGAGE").summary

    assert "2026년 12월 30일에 발급한 등기부를 2027년 1월 2일에 분석한 결과입니다." in summary
    assert "발급한 뒤에 바뀐 내용은 들어 있지 않으니" in summary  # 분석일이 아니라 발급일 기준이다
    assert "문제가 없다는 보장은 아닙니다" in summary

    saved["data"]["issued_date"] = None  # 발급일을 모르면 분석일만 말한다
    assert "발급한 등기부" not in _answer(saved).summary


def test_report_time_is_korean_time() -> None:
    """저장값은 UTC다. 한국 시간 1월 2일 오전 8시의 분석을 1월 1일이라고 하지 않는다."""
    saved = _saved()
    saved["data"]["analyzed_at"] = "2027-01-01T23:00:00Z"

    assert _answer(saved).report_created_at.isoformat() == "2027-01-02T08:00:00+09:00"


def test_report_time_without_timezone_is_rejected() -> None:
    saved = _saved()
    saved["data"]["analyzed_at"] = "2027-01-01T23:00:00"

    with pytest.raises(ReportFormatError):
        _answer(saved)


def test_unchecked_items_include_building_notes() -> None:
    items = _answer(_saved(notes=["MULTI_TENANT"]), "UNCHECKED_ITEMS").unchecked_items

    assert len(items) == len(UNCHECKED_ITEMS) + 1
    assert items[-1].startswith("다가구·다중주택")


def test_every_code_has_text() -> None:
    """판정 코드가 늘면 설명 문구도 추가해야 한다."""
    actions = {rule.action_key for rule in REGISTRY_RULES} | {ACTION_KEY}
    actions |= {
        building_checks.USE_ACTION_KEY,
        building_checks.ADDRESS_ACTION_KEY,
        building_checks.MULTI_LOT_ACTION_KEY,
    }
    notes = {
        building_checks.NOTE_OFFICETEL,
        building_checks.NOTE_BASEMENT,
        building_checks.NOTE_MULTI_TENANT,
    }
    codes = {rule.code for rule in REGISTRY_RULES}
    codes |= {"DEPOSIT_RATIO", building_checks.USE_CODE, building_checks.ADDRESS_CODE}
    reasons = {f"CONTRACT_{building_checks.USE_CODE}_{r}" for r in (
        "RESIDENTIAL", "NON_RESIDENTIAL", "MIXED", "UNREADABLE")}  # fmt: skip
    reasons |= {f"CONTRACT_{building_checks.ADDRESS_CODE}_{r}" for r in (
        "SAME", "DIFFERENT", "MULTI_LOT", "UNREADABLE")}  # fmt: skip

    assert actions <= set(report_query.ACTION_TEXTS)
    assert {*UNCHECKED_ITEMS, *notes} <= set(report_query.UNCHECKED_TEXTS)
    assert codes == set(report_query.FINDING_TITLES)
    assert reasons <= set(report_query.REASON_TEXTS)
    sections = {section.removeprefix("FINDING:") for section in ReportSection}
    assert sections - {"SUMMARY", "UNCHECKED_ITEMS"} == codes


def test_texts_do_not_say_safe() -> None:
    """ "안전"이라는 표현을 쓰지 않는다(D-22)."""
    texts = [report_query.REASON_TEXTS, report_query.ACTION_TEXTS, report_query.UNCHECKED_TEXTS]

    assert "안전" not in json.dumps(texts, ensure_ascii=False)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(404, json={"code": "NOT_FOUND"}), NotFoundError),
        (httpx.Response(403, json={"code": "FORBIDDEN_RESOURCE"}), ExternalAPIError),
        (httpx.Response(200, text="<html>"), ExternalAPIError),
        (httpx.ReadTimeout("비밀 주소"), ExternalAPIError),
        (httpx.Response(200, json={"data": {"address": "비밀 주소"}}), ReportFormatError),
        (httpx.Response(200, text="null"), ReportFormatError),
    ],
)
async def test_failures_do_not_leak_report(spring, caplog, response, error) -> None:
    spring.response = response

    with pytest.raises(error) as e:
        await _ask("FINDING:MORTGAGE")

    assert e.value.message == type(e.value).message
    assert "비밀 주소" not in caplog.text


@pytest.mark.parametrize(
    "changes",
    [
        {"source_result_id": "../runs/complete"},
        {"requested_sections": ["ALL"]},
        {"auth_context": {}},
        {"auth_context": {"member_id": "guest-1"}},
    ],
)
def test_wrong_input_is_rejected(changes) -> None:
    with pytest.raises(ValidationError):
        report_query.ReportQueryRequest.model_validate(_input(**changes))
