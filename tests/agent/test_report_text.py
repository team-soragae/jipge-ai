"""위험분석 보고서 답변 테스트. 모든 값은 합성 데이터다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_report_text.py -v
"""

from datetime import date
from typing import Any

import httpx
import pytest

from app.agent.report_text import (
    DIFFERENT_ADDRESS_TEXT,
    NO_LAW_TEXT,
    SECTION_KEYWORDS,
    UNKNOWN_TEXT,
    choose_sections,
    compose_answer,
    describe_report,
    find_report_id,
    hide_private,
)
from app.agent.tool_runner import get_risk_report, search_law
from app.core.exceptions import ExternalAPIError
from app.domains.contract import tools
from app.domains.contract.risk.report import NOTICE_TEXTS, SUMMARY_TEMPLATES
from app.domains.contract.risk.report_query import ReportSection
from app.schemas.tool_result import ToolResultStatus

REPORT_ID = "res_01JEXAMPAAAAAAAAAAAAAAAAAA"


def shown(result_id: str | None, type_: str = "RiskReportCard") -> dict[str, Any]:
    return {"componentId": "cmp_1", "resultId": result_id, "type": type_, "stateVersion": 1}


def finding(code: str = "MORTGAGE", level: str = "CHECK_NEEDED", **changes: Any) -> dict[str, Any]:
    return {
        "code": code,
        "title": "근저당",
        "level": level,
        "level_label": "확인 필요",
        "explanation": "채권최고액은 모두 240,000,000원입니다.",
        "action": "실제 잔액을 확인하세요.",
        **changes,
    }


def report(**changes: Any) -> dict[str, Any]:
    return {
        "address_masked": "마포구 월드컵로",
        "overall_level_label": "확인 필요",
        "summary": "확인이 필요한 항목이 1건 있어요.",
        "findings": [finding()],
        "unchecked_items": [],
        "notices": list(NOTICE_TEXTS.values()),
        **changes,
    }


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({}, None),
        ({"shownResults": None}, None),
        ({"shownResults": [{"componentId": "cmp_1"}]}, None),
        ({"shownResults": [shown("res_1", "PolicyResultCard"), shown(None)]}, None),
        ({"shownResults": [shown("res_1"), shown("res_2")]}, "res_2"),
    ],
)
def test_find_report_id_picks_latest_report(state, expected) -> None:
    assert find_report_id(state) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("이 집 왜 위험해?", []),
        ("가압류가 뭐야?", ["FINDING:PROVISIONAL_SEIZURE"]),
        ("압류랑 가압류 있어?", ["FINDING:PROVISIONAL_SEIZURE", "FINDING:SEIZURE"]),
        ("근저당 채권 최고액이 얼마야?", ["FINDING:MORTGAGE"]),
        ("보증금 비율은?", ["DEPOSIT_RATIO"]),
    ],
)
def test_choose_sections(text: str, expected: list[str]) -> None:
    assert choose_sections(text) == expected


def test_sections_are_known_to_tool() -> None:
    assert {section for _, section in SECTION_KEYWORDS} <= set(ReportSection)


def test_describe_report_keeps_tool_sentences() -> None:
    answer = describe_report(report())
    for text in ("마포구 월드컵로", "확인 필요", "240,000,000원", "실제 잔액을 확인하세요."):
        assert text in answer
    # 고지는 두 문장만 넣는다(prompt-policy 5.1절)
    assert answer.endswith(
        f"{NOTICE_TEXTS['AI_REFERENCE_ONLY']}\n{NOTICE_TEXTS['ISSUED_DATE_OLD']}"
    )
    assert NOTICE_TEXTS["DATA_SOURCES"] not in answer


def test_different_address_comes_first() -> None:
    answer = describe_report(report(findings=[finding(), finding("ADDRESS_MATCH", "SIGNAL")]))
    assert answer.startswith(DIFFERENT_ADDRESS_TEXT)


def test_unknown_is_not_called_safe() -> None:
    assert UNKNOWN_TEXT in describe_report(report(findings=[finding(level="UNKNOWN")]))


def test_summary_does_not_point_to_report_screen() -> None:
    answer = describe_report(report(summary=SUMMARY_TEMPLATES["NO_SIGNAL"], findings=[]))
    assert "아래" not in answer


@pytest.mark.anyio
async def test_get_risk_report_passes_member_but_does_not_save_it(monkeypatch) -> None:
    """실제 Tool의 입력 검사를 통과하는지도 함께 본다."""
    received = []

    async def fake_fetch(client: httpx.AsyncClient, result_id: str, member_id: int) -> Any:
        received.append((result_id, member_id))
        return {}

    def fake_answer(output: Any, req: Any) -> Any:
        return tools.ReportQueryResult.model_construct(status=ToolResultStatus.OK, data=None)

    monkeypatch.setattr(tools, "fetch_report", fake_fetch)
    monkeypatch.setattr(tools, "build_answer", fake_answer)
    run = await get_risk_report(REPORT_ID, ["FINDING:MORTGAGE"], "7", date(2027, 1, 2))

    assert received == [(REPORT_ID, 7)]
    assert "auth_context" not in run.saved_input


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("보증금 3억 원인데 근저당 위험해?", "보증금 인데 근저당 위험해?"),
        ("월드컵로 999 101동 1203호 압류 있어?", "압류 있어?"),
        ("서교동 12-3 집 괜찮아?", "집 괜찮아?"),
        ("010-1234-5678로 연락해", "로 연락해"),
        ("제3조의2가 뭐야?", "제3조의2가 뭐야?"),
    ],
)
def test_hide_private(text: str, expected: str) -> None:
    assert hide_private(text) == expected


LAW = {
    "law_name": "주택임대차보호법",
    "article": "제3조의2",
    "title": "보증금의 회수",
    "url": "https://www.law.go.kr/example",
}


def test_compose_answer_keeps_tool_sentences_and_sources() -> None:
    answer = compose_answer(report(), "LLM 답이에요.", [(LAW, "조항 설명이에요.")])
    # 이유와 확인할 일은 Tool의 문장 그대로다
    assert "■ 근저당: 확인 필요\n채권최고액은 모두 240,000,000원입니다.\n실제 잔액을" in answer
    assert answer.index("LLM 답이에요.") < answer.index("■ 근저당") < answer.index("조항 설명")
    assert (
        "주택임대차보호법 제3조의2(보증금의 회수): 조항 설명이에요.\nhttps://www.law.go.kr/example"
        in answer
    )
    assert NOTICE_TEXTS["AI_REFERENCE_ONLY"] in answer
    assert NO_LAW_TEXT not in answer


def test_compose_answer_says_when_no_law_matches() -> None:
    different = report(findings=[finding("ADDRESS_MATCH", "SIGNAL")])
    answer = compose_answer(different, "주소가 달라요.", [])
    assert answer.startswith(DIFFERENT_ADDRESS_TEXT)
    assert NO_LAW_TEXT in answer


@pytest.mark.anyio
@pytest.mark.parametrize(("failures", "works"), [(1, True), (2, False)])
async def test_law_search_retries_once(monkeypatch, failures: int, works: bool) -> None:
    calls = []

    class FakeTool:
        args_schema = tools.LawSearchRequest

        async def ainvoke(self, tool_input: dict[str, Any]) -> Any:
            calls.append(tool_input["question"])
            if len(calls) <= failures:
                raise ExternalAPIError
            return tools.LawSearchResult.model_construct(status=ToolResultStatus.OK, data=None)

    monkeypatch.setattr("app.agent.tool_runner.get_tool", lambda name: FakeTool())
    if works:
        run = await search_law("근저당", date(2027, 1, 2))
        assert "question" not in run.saved_input
    else:
        with pytest.raises(ExternalAPIError):
            await search_law("근저당", date(2027, 1, 2))
    assert len(calls) == 2
