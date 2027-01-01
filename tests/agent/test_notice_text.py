"""공고 내용 질문 처리 테스트. 공고 문단은 모두 합성이다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_notice_text.py -v
"""

import asyncio
from datetime import date
from typing import Any

import pytest

from app.agent import tool_runner
from app.agent.cards import build_notice_card
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.notice_text import (
    GUIDE_NOTE,
    NO_PASSAGE_TEXT,
    ask_which_notice,
    count_to_search,
    describe_passages,
    make_question,
    points_to_notice,
    shown_titles,
)
from app.agent.tool_runner import search_notice_text
from app.schemas.tool_result import ToolResult
from app.tools.registry import get_tool

TODAY = date(2027, 1, 1)


def passage(title: str = "행복주택 공고", **changes: Any) -> dict[str, Any]:
    return {
        "chunk_id": "1",
        "notice_id": "n_1",
        "notice_title": title,
        "source_title": f"{title}문",
        "page": 3,
        "clause": "2. 신청 자격",
        "content": "만 19세 이상 39세 이하",
        "url": "https://example.com/1",
        "score": 0.7123,
    } | changes


def found(*passages: dict[str, Any]) -> dict[str, Any]:
    return {"data": {"notices": [], "passages": list(passages)}}


def notice_card(*titles: str) -> dict[str, Any]:
    notices = [
        {
            "notice_id": title,
            "policy_id": None,
            "title": title,
            "district": None,
            "sigungu_code": None,
            "apply_start": "2027-01-11",
            "apply_end": "2027-01-13",
            "apply_status": "UPCOMING",
            "is_previous": False,
            "expected_next_month": None,
            "url": "https://example.com/1",
        }
        for title in titles
    ]
    return build_notice_card(
        {"data": {"notices": notices}, "basis": {"evaluation_date": "2027-01-01"}}
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("이 공고 신청 자격 알려 줘", True),
        ("이거 계약금 언제까지 내?", True),
        ("행복주택 공고 소득 기준이 뭐야?", False),
    ],
)
def test_points_to_notice(text: str, expected: bool) -> None:
    assert points_to_notice(text) is expected


def test_shown_titles_reads_names_from_real_card() -> None:
    """카드 요약 모양이 바뀌면 여기서 깨진다. 이름에 괄호가 있어도 그대로 꺼낸다."""
    titles = ["행복주택 공고", "집주인 임대주택(매입형) 공고"]
    assert shown_titles(notice_card(*titles)) == titles
    assert shown_titles(notice_card()) == []
    assert shown_titles({"type": "PolicyResultCard", "fallbackText": "공고 1건: 가(나)"}) == []
    assert shown_titles(None) == []


def test_ask_which_notice_lists_names() -> None:
    assert "- 행복주택 공고\n- 미리내집 공고" in ask_which_notice(
        ["행복주택 공고", "미리내집 공고"]
    )
    assert ask_which_notice([]).count("\n") == 0


def test_question_hides_own_income_but_keeps_other_numbers() -> None:
    income = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.INCOME_HOUSEHOLDMONTHLYKRW,
        value="240",
        unit=Unit.MANWON,
        period=Period.MONTH,
    )
    text = "월급 240만원인데 1인 가구 소득 기준이 뭐야?"
    with_income = Intent(task=TaskName.SEARCH_NOTICE_TEXT, slots=[income])
    without = Intent(task=TaskName.SEARCH_NOTICE_TEXT, slots=[])

    question = make_question(text, with_income, None)
    assert "240" not in question
    assert "1인 가구 소득 기준" in question
    assert make_question("월 20만원 지원은 몇 달이야?", without, None).startswith("월 20만원")
    assert make_question("자격은?", without, "행복주택 공고") == "행복주택 공고 자격은?"
    assert len(make_question("가" * 900, without, None)) == 500


def test_passage_is_shown_with_source_and_without_score() -> None:
    answer = describe_passages(found(passage()), None)
    assert "■ 행복주택 공고문, 3쪽, 2. 신청 자격\n만 19세 이상 39세 이하" in answer
    assert "원문: https://example.com/1" in answer
    assert "0.7123" not in answer
    assert GUIDE_NOTE not in answer


def test_only_passages_of_the_asked_notice_are_used() -> None:
    result = found(passage("미리내집 공고"), passage("행복주택 공고"))
    answer = describe_passages(result, "행복주택 공고")
    assert "미리내집" not in answer
    assert describe_passages(result, "장기전세 공고") == NO_PASSAGE_TEXT
    assert describe_passages(found(), None) == NO_PASSAGE_TEXT


def test_notice_comes_before_guide_page() -> None:
    guide = passage("행복주택 안내", source_title="[포털 안내] 행복주택", page=None, clause=None)
    answer = describe_passages(found(guide, passage()), None)
    assert answer.index("■ 행복주택 공고문") < answer.index("■ [포털 안내] 행복주택\n")
    assert answer.endswith(GUIDE_NOTE)


def test_long_passage_is_shown_whole() -> None:
    assert "가" * 800 in describe_passages(found(passage(content="가" * 800)), None)


def test_shows_two_passages_and_asks_more_only_for_one_notice() -> None:
    answer = describe_passages(found(passage(), passage(), passage()), None)
    assert answer.count("■") == 2
    assert count_to_search(None) == 2
    assert count_to_search("행복주택 공고") == 10


class FakeSearchTool:
    args_schema = get_tool("policy_search_notices").args_schema

    def __init__(self, wait: float = 0) -> None:
        self.inputs: list[dict[str, Any]] = []
        self.wait = wait

    async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
        self.inputs.append(tool_input)
        await asyncio.sleep(self.wait)
        return ToolResult[Any](
            status="OK",
            data={"notices": [], "passages": [passage()]},
            missing_fields=[],
            warnings=[],
            assumptions=[],
            basis={"evaluation_date": TODAY},
            rule_version=None,
            data_version=None,
        )


@pytest.mark.anyio
async def test_search_does_not_keep_question(monkeypatch) -> None:
    tool = FakeSearchTool()
    monkeypatch.setattr(tool_runner, "get_tool", lambda name: tool)
    run = await search_notice_text("신청 자격은?", 2, TODAY)
    assert tool.inputs[0]["question"] == "신청 자격은?"
    assert tool.inputs[0]["top_k"] == 2
    assert "question" not in run.saved_input


@pytest.mark.anyio
async def test_slow_search_stops_before_turn_limit(monkeypatch) -> None:
    monkeypatch.setattr(tool_runner, "get_tool", lambda name: FakeSearchTool(wait=5))
    monkeypatch.setattr(tool_runner, "NOTICE_TEXT_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(TimeoutError):
        await search_notice_text("신청 자격은?", 2, TODAY)
