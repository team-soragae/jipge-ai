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
    NO_SUMMARY_TEXT,
    ask_which_notice,
    choose_passages,
    compose_notice_answer,
    make_question,
    name_document,
    point_to_source,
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


GUIDE = passage("행복주택 안내", source_title="[포털 안내] 행복주택", page=None, clause=None)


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


def test_only_passages_of_the_asked_notice_are_used() -> None:
    result = found(passage("미리내집 공고"), passage("행복주택 공고"))
    chosen = choose_passages(result, "행복주택 공고")
    assert [p["notice_title"] for p in chosen] == ["행복주택 공고"]
    assert choose_passages(result, "장기전세 공고") == []


def test_notice_comes_before_guide_page() -> None:
    chosen = choose_passages(found(GUIDE, passage()), None)
    assert [p["source_title"] for p in chosen] == ["행복주택 공고문", "[포털 안내] 행복주택"]


def choose(*passages: dict[str, Any]) -> list[str]:
    return [p["chunk_id"] for p in choose_passages(found(*passages), None)]


def test_same_page_passage_follows_the_picked_one() -> None:
    """순위마다 나뉜 문단 중 일부만 앞에 나와도 같은 쪽의 나머지를 함께 쓴다."""
    other = {"notice_id": "n_2", "source_title": "다른 공고문"}
    assert choose(
        passage(chunk_id="2순위"),
        passage(chunk_id="다른 공고", **other),
        passage(chunk_id="다른 쪽", page=9),
        passage(chunk_id="다른 문서", source_title="행복주택 부록"),
        passage(chunk_id="3순위"),
    ) == ["2순위", "3순위", "다른 공고"]


def test_same_page_passages_are_limited() -> None:
    assert len(choose(*[passage()] * 10)) == 5


def test_guide_has_no_page_to_share() -> None:
    assert len(choose(GUIDE, GUIDE, GUIDE)) == 2


def test_answer_has_each_link_once() -> None:
    other = passage("미리내집 공고", url="https://example.com/2")
    answer = compose_notice_answer(" 요약이에요. ", [passage(page=5), passage(), other])
    assert answer == (
        "요약이에요.\n\n출처: 행복주택 공고문, 3쪽, 5쪽\nhttps://example.com/1\n"
        "출처: 미리내집 공고문, 3쪽\nhttps://example.com/2"
    )


def test_documents_with_same_link_share_it() -> None:
    answer = compose_notice_answer("요약", [passage(), passage(source_title="행복주택 FAQ")])
    assert answer.endswith(
        "출처: 행복주택 공고문, 3쪽\n출처: 행복주택 FAQ, 3쪽\nhttps://example.com/1"
    )


def test_list_written_in_one_line_is_split() -> None:
    answer = compose_notice_answer("기준이에요. - 1순위: 소득 50% - 가산 - 2순위", [passage()])
    assert answer.startswith("기준이에요.\n- 1순위: 소득 50% - 가산 - 2순위\n\n")


def test_document_name_tells_guide_page() -> None:
    assert name_document(GUIDE) == "행복주택 안내 페이지"
    assert name_document(passage()) == "행복주택 공고문"


def test_source_tells_guide_page_without_page_number() -> None:
    source = "출처: 행복주택 안내 페이지\nhttps://example.com/1"
    assert compose_notice_answer("요약", [GUIDE]) == f"요약\n\n{source}"
    assert point_to_source([GUIDE]) == f"{NO_SUMMARY_TEXT}\n\n{source}"


def test_source_guide_shows_pages_but_not_passage_text() -> None:
    answer = point_to_source([passage(page=25), passage(page=22), passage(page=25)])
    assert answer == (
        f"{NO_SUMMARY_TEXT}\n\n출처: 행복주택 공고문, 22쪽, 25쪽\nhttps://example.com/1"
    )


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
