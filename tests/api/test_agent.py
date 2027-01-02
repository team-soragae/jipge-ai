"""Agent 대화 API 테스트. Spring·Valkey·LLM은 가짜로 대신한다. 서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/api/test_agent.py -v
"""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.agent import tool_runner
from app.agent.chain import NO_REGION_TEXT, NOTICES_FAILED_TEXT, WAIT_REGION_TEXT
from app.agent.follow_up import SAME_NOTICES_TEXT
from app.agent.general_llm import GeneralAnswer, GeneralKind, GeneralLLM
from app.agent.intent import Intent, IntentLLM, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.llm_limit import LLMCallLimitError
from app.agent.notice_llm import NoticeAnswer
from app.agent.notice_text import NO_PASSAGE_TEXT, NO_SUMMARY_TEXT
from app.agent.pending import DECLINED_TEXT
from app.agent.report_llm import LawNote, ReportAnswer
from app.agent.report_text import NO_LAW_TEXT, NO_REPORT_TEXT
from app.agent.service_area import OUTSIDE_TEXT, SEOUL_ONLY_TEXT
from app.agent.what_if import ASK_SUPPOSED_TEXT
from app.api import agent
from app.api.agent import (
    RISK_INPUT_TEXT,
    RISK_LOGIN_TEXT,
    UNSUPPORTED_TEXT,
    MessageInput,
    OnboardingInput,
    _run_turn,
    _split_tokens,
    _token_delay,
)
from app.clients import spring
from app.clients.jwks import UpstreamUnavailableError
from app.core.exceptions import ExternalAPIError
from app.domains.housing.workplace import HousingAddressOutOfRangeError
from app.schemas.tool_result import ToolResult
from app.tools.mock_results import load_mock_result
from app.tools.registry import get_tool


@pytest.mark.parametrize(
    "text, expected",
    [
        ("안녕", ["안녕"]),
        ("동네 추천해줘", ["동네 ", "추천해줘"]),
        ("월세 지원 받을 수 있어?", ["월세 ", "지원 ", "받을 ", "수 ", "있어?"]),
    ],
)
def test_split_tokens(text: str, expected: list[str]) -> None:
    assert _split_tokens(text) == expected


@pytest.mark.parametrize("text", ["안녕", "동네 추천해줘", "두  칸 띄어쓰기", " 앞뒤 공백 "])
def test_split_tokens_join_back(text: str) -> None:
    # 조각을 다 붙이면 원래 문장이어야 화면에 같은 답변이 그려진다
    assert "".join(_split_tokens(text)) == text


@pytest.mark.parametrize(
    ("count", "total"),
    [(1, 0.05), (20, 1.0), (60, 3.0), (61, 3.0), (400, 3.0)],
)
def test_token_delay_limits_total(count: int, total: float) -> None:
    # 짧은 답변은 원래 속도로, 긴 답변은 합이 3초를 넘지 않게 보낸다
    assert _token_delay(count) * count == pytest.approx(total)


# ---------------------------------------------------------------------------
# _run_turn: 의도 → 카드 → 문장 → 완료 보고
# ---------------------------------------------------------------------------
TURN = {
    "turnId": "t_1",
    "turnToken": "turn-token",
    "subject": {"type": "MEMBER", "id": "1"},
    "stateVersion": 3,
    "state": {},
}


async def run_message(turn: dict[str, Any], text: str) -> None:
    await _run_turn("key", turn, MessageInput(type="message", text=text))


def llm_returning(task: TaskName | None) -> IntentLLM:
    """항상 같은 Task를 고르는 가짜 LLM을 만든다."""

    async def llm(text: str) -> Intent:
        return Intent(task=task, slots=[])

    return llm


async def broken_llm(text: str) -> Intent:
    raise RuntimeError("LLM 장애")


@pytest.fixture
def run_turn_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Valkey와 Spring을 가짜로 바꾸고, 보낸 이벤트와 보고를 모은다."""
    calls: dict[str, list[Any]] = {
        "events": [],
        "complete": [],
        "fail": [],
        "state": [],
        "answer": [],
        "results": [],
        "tool_inputs": [],
    }

    class FakeHousingTool:  # 지역추천은 DB가 필요해 가짜로 바꾼다. 정책은 실제 Tool이 돈다
        args_schema = get_tool("housing_recommend_regions").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            calls["tool_inputs"].append(tool_input)
            return ToolResult[Any](**load_mock_result("housing_recommend_regions"))

    def fake_get_tool(name: str) -> Any:
        return FakeHousingTool() if name == "housing_recommend_regions" else get_tool(name)

    monkeypatch.setattr(tool_runner, "get_tool", fake_get_tool)

    async def fake_publish(key: str, event: str, data: dict[str, Any]) -> None:
        calls["events"].append((event, data))

    async def fake_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        calls["complete"].append((turn_id, turn_token))
        calls["state"].append(report["state"])
        calls["answer"].append(report["assistantMessage"])
        calls["results"].append(report["results"])
        return {"assistantMessageId": "m_1", "stateVersion": 4}

    async def fake_fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        calls["fail"].append((turn_id, turn_token))

    monkeypatch.setattr(agent, "publish_event", fake_publish)
    monkeypatch.setattr(agent.spring, "complete_turn", fake_complete)
    monkeypatch.setattr(agent.spring, "fail_turn", fake_fail)
    monkeypatch.setattr(agent, "TOKEN_DELAY_SECONDS", 0)
    # .env에 키가 있어도 테스트에서 실제 Gemini를 부르지 않는다
    monkeypatch.setattr(agent, "get_intent_llm", lambda: None)
    monkeypatch.setattr(agent, "get_report_llm", lambda: None)
    monkeypatch.setattr(agent, "get_notice_llm", lambda: None)
    monkeypatch.setattr(agent, "get_general_llm", lambda: None)
    return calls


# 지역추천에 꼭 필요한 조건이 모두 있는 state
READY_STATE = {
    "conditions": {
        "work": {"address": "강남역"},
        "commute": {"maxMinutes": 40},
        "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
        "housing": {"rentTypes": ["MONTHLY"]},
    }
}
REGION_CARD = "RegionRecommendationCard"
POLICY_CARD = "PolicyResultCard"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "text, llm, expected_card",
    [
        # LLM이 없으면 키워드로 고른다
        ("동네 추천해줘", None, REGION_CARD),
        ("청년월세 지원 받을 수 있어?", None, POLICY_CARD),
        ("오늘 날씨 어때?", None, None),
        # LLM 결과를 쓴다. 키워드로는 지역추천이 나오는 문장이라 구분된다
        ("동네 추천해줘", llm_returning(TaskName.JUDGE_ELIGIBILITY), POLICY_CARD),
        # TASK_HANDLERS에 없는 Task는 오류가 아니라 안내 문장으로 끝난다
        ("동네 추천해줘", llm_returning(None), None),
        # LLM이 실패하면 키워드로 고른다
        ("동네 추천해줘", broken_llm, REGION_CARD),
    ],
    ids=["키워드-지역", "키워드-정책", "키워드-없음", "LLM-정책", "LLM-처리못함", "LLM-실패"],
)
async def test_run_turn_sends_card_for_intent(
    monkeypatch: pytest.MonkeyPatch,
    run_turn_calls: dict[str, list[Any]],
    text: str,
    llm: IntentLLM | None,
    expected_card: str | None,
) -> None:
    """의도에 맞는 카드를 보내고 done으로 끝난다. 처리할 수 없으면 카드 없이 안내 문장을 보낸다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)

    await run_message({**TURN, "state": READY_STATE}, text)

    events = run_turn_calls["events"]
    cards = [data["type"] for event, data in events if event == "card"]
    answer = "".join(data["text"] for event, data in events if event == "token")
    assert cards == ([expected_card] if expected_card else [])
    # 답변 글을 모두 보낸 뒤에 카드를 보낸다(인터페이스 명세 4.2)
    names = [event for event, _ in events]
    assert names == ["token"] * names.count("token") + ["card"] * len(cards) + ["done"]
    assert (answer == UNSUPPORTED_TEXT) == (expected_card is None)
    assert events[-1][0] == "done"


# 접수 때 받은 턴 토큰을 완료·실패 보고에 돌려준다 (Refs #19)
@pytest.mark.anyio
async def test_run_turn_reports_complete_with_turn_token(run_turn_calls) -> None:
    await run_message(TURN, "안녕")

    assert run_turn_calls["complete"] == [("t_1", "turn-token")]
    assert run_turn_calls["fail"] == []
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_run_turn_reports_fail_with_turn_token(run_turn_calls, monkeypatch) -> None:
    async def broken_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        raise RuntimeError("완료 보고 실패")

    monkeypatch.setattr(agent.spring, "complete_turn", broken_complete)

    await run_message(TURN, "안녕")

    assert run_turn_calls["fail"] == [("t_1", "turn-token")]
    assert run_turn_calls["events"][-1][0] == "error"


# ---------------------------------------------------------------------------
# 120초 제한 (Refs #32)
# ---------------------------------------------------------------------------
@pytest.fixture
def failures(run_turn_calls, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Spring에 보낸 실패 보고 본문을 모은다."""
    reports: list[dict[str, Any]] = []

    async def fake_fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        reports.append(report)

    monkeypatch.setattr(agent.spring, "fail_turn", fake_fail)
    return reports


@pytest.mark.anyio
async def test_run_turn_stops_after_time_limit(run_turn_calls, failures, monkeypatch) -> None:
    """제한을 넘으면 멈추고 TIMEOUT으로 끝낸다. 이미 만든 카드는 보내고 실패 보고에도 남긴다."""
    monkeypatch.setattr(agent, "TURN_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(agent, "TOKEN_DELAY_SECONDS", 60)  # 카드를 만든 뒤 문장에서 멈추게 한다

    await run_message({**TURN, "state": READY_STATE}, "동네 추천해줘")

    [card] = [data for event, data in run_turn_calls["events"] if event == "card"]
    [report] = failures
    event, error = run_turn_calls["events"][-1]
    assert (event, error["code"], error["retryable"]) == ("error", "TIMEOUT", True)
    assert error["partial"] is True  # 카드가 저장됐다
    assert error["detail"] == "처리 시간이 길어져 작업을 멈췄어요. 다시 시도해주세요."
    assert report["code"] == "TIMEOUT"
    assert [c["resultId"] for c in report["components"]] == [card["resultId"]]
    assert [r["resultId"] for r in report["results"]] == [card["resultId"]]
    assert run_turn_calls["complete"] == []


@pytest.mark.anyio
async def test_error_is_sent_even_if_cards_cannot_be_sent(
    run_turn_calls, failures, monkeypatch
) -> None:
    """카드를 보내지 못해도 error는 보낸다. 안 보내면 화면이 끝을 받지 못한다."""
    events = []

    async def publish(key: str, event: str, data: dict[str, Any]) -> None:
        if event == "card":
            raise RuntimeError("Valkey 장애")
        events.append(event)

    monkeypatch.setattr(agent, "publish_event", publish)

    await run_message({**TURN, "state": READY_STATE}, "동네 추천해줘")

    assert len(failures) == 1
    assert events[-1] == "error"
    assert "done" not in events


@pytest.mark.anyio
@pytest.mark.parametrize(
    "text, report_works",
    [("동네 추천해줘", False), ("안녕", True)],
    ids=["카드를-저장하지-못함", "카드가-없음"],
)
async def test_partial_is_false_when_no_card_is_saved(
    run_turn_calls, monkeypatch, text: str, report_works: bool
) -> None:
    """partial은 카드를 보냈는지가 아니라 저장됐는지다. 보고가 실패하면 카드를 보냈어도 false다."""

    async def broken(*args: Any) -> dict[str, Any]:
        raise RuntimeError("Spring 장애")

    monkeypatch.setattr(agent.spring, "complete_turn", broken)
    if not report_works:
        monkeypatch.setattr(agent.spring, "fail_turn", broken)

    await run_message({**TURN, "state": READY_STATE}, text)

    cards = [event for event, _ in run_turn_calls["events"] if event == "card"]
    event, error = run_turn_calls["events"][-1]
    assert len(cards) == (0 if report_works else 1)
    assert (event, error["partial"]) == ("error", False)


@pytest.mark.anyio
async def test_time_limit_excludes_completion_report(run_turn_calls, monkeypatch) -> None:
    """완료 보고가 늦어도 끊지 않는다. 저장된 답변에 오류를 보여 주지 않기 위해서다."""

    async def slow_complete(*args: Any) -> dict[str, Any]:
        await asyncio.sleep(0.3)
        return {"assistantMessageId": "m_1", "stateVersion": 4}

    monkeypatch.setattr(agent, "TURN_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(agent.spring, "complete_turn", slow_complete)

    await run_message(TURN, "안녕")

    assert run_turn_calls["events"][-1][0] == "done"
    assert run_turn_calls["fail"] == []


@pytest.mark.anyio
async def test_other_timeout_is_not_reported_as_time_limit(
    run_turn_calls, failures, monkeypatch
) -> None:
    """Spring 응답이 늦은 것 같은 다른 시간 초과는 AI_FAILED다."""

    async def timed_out(*args: Any) -> dict[str, Any]:
        raise TimeoutError

    monkeypatch.setattr(agent.spring, "complete_turn", timed_out)

    await run_message(TURN, "안녕")

    assert [report["code"] for report in failures] == ["AI_FAILED"]
    assert run_turn_calls["events"][-1][1]["code"] == "AI_FAILED"


# ---------------------------------------------------------------------------
# 대화 조건 저장: 실제 조건만 완료 보고의 state에 넣는다
# ---------------------------------------------------------------------------
SAVED_STATE = {
    "conditions": {"budget": {"depositMaxKrw": 10_000_000}, "income": None},
    "shownResults": [{"resultId": "res_1"}],
    "pendingQuestion": None,
}


def llm_with_income(task: TaskName) -> IntentLLM:
    """월급 300만 원을 실제 조건으로 뽑는 가짜 LLM을 만든다."""
    income = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.INCOME_HOUSEHOLDMONTHLYKRW,
        value="300",
        unit=Unit.MANWON,
        period=Period.MONTH,
    )

    async def llm(text: str) -> Intent:
        return Intent(task=task, slots=[income])

    return llm


@pytest.mark.anyio
async def test_run_turn_saves_real_condition(run_turn_calls, monkeypatch) -> None:
    """실제 조건은 합쳐서 보고한다. 다른 조건과 다른 키는 그대로다."""
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_with_income(TaskName.JUDGE_ELIGIBILITY)
    )

    await run_message({**TURN, "state": SAVED_STATE}, "이제 월급이 300이야. 지원돼?")

    assert run_turn_calls["state"] == [
        {
            "conditions": {
                "budget": {"depositMaxKrw": 10_000_000},
                "income": {"householdMonthlyKrw": 3_000_000},
            },
            "shownResults": [{"resultId": "res_1"}],
            "pendingQuestion": {
                "task": "JUDGE_ELIGIBILITY",
                "paths": [
                    "conditions.person.birthDate",
                    "conditions.person.livesWithParents",
                    "conditions.household.size",
                    "conditions.person.birthYear",
                ],
            },
        }
    ]
    # 답변에 무엇이 바뀌었는지 적는다. 소득 금액은 적지 않는다
    [answer] = run_turn_calls["answer"]
    assert answer.startswith("조건을 반영했어요: 월 소득\n\n")
    assert "300" not in answer
    # 화면에 보낸 조각과 저장한 답변이 같다
    tokens = [data["text"] for event, data in run_turn_calls["events"] if event == "token"]
    assert "".join(tokens) == answer


@pytest.mark.anyio
@pytest.mark.parametrize(
    "text, task",
    [
        ("월급이 300이 되면 지원돼?", TaskName.SIMULATE_ELIGIBILITY),
        ("만약 월급이 300이면 지원돼?", TaskName.JUDGE_ELIGIBILITY),
    ],
    ids=["가정", "의도를-잘못-뽑은-가정"],
)
async def test_run_turn_keeps_state_for_hypothetical(
    run_turn_calls, monkeypatch, text: str, task: TaskName
) -> None:
    """가정이면 LLM이 실제 조건으로 뽑아도 조건을 저장하지 않는다(C3)."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_income(task))

    await run_message({**TURN, "state": SAVED_STATE}, text)

    [state] = run_turn_calls["state"]
    # 자격을 다시 판정했으면 다음에 물을 조건만 달라진다
    assert {**state, "pendingQuestion": None} == SAVED_STATE


@pytest.mark.anyio
@pytest.mark.parametrize("state", [{}, {"conditions": None}, {"conditions": {}}])
async def test_run_turn_saves_first_condition(run_turn_calls, monkeypatch, state) -> None:
    """저장된 조건이 하나도 없어도 첫 조건을 저장한다."""
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_with_income(TaskName.JUDGE_ELIGIBILITY)
    )

    await run_message({**TURN, "state": state}, "월급 300인데 지원돼?")

    [saved] = run_turn_calls["state"]
    assert saved["conditions"] == {"income": {"householdMonthlyKrw": 3_000_000}}


# ---------------------------------------------------------------------------
# 대화 조건으로 Tool 실행 (Refs #26)
# ---------------------------------------------------------------------------
def llm_with_commute(minutes: str) -> IntentLLM:
    """통근 시간을 말하며 지역추천을 요청한 것으로 뽑는 가짜 LLM을 만든다."""
    slot = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.COMMUTE_MAXMINUTES,
        value=minutes,
        unit=Unit.MINUTES,
        period=Period.NONE,
    )

    async def llm(text: str) -> Intent:
        return Intent(task=TaskName.RECOMMEND_REGIONS, slots=[slot])

    return llm


@pytest.mark.anyio
async def test_run_turn_uses_condition_from_this_message(run_turn_calls, monkeypatch) -> None:
    """이번 문장의 조건이 Tool 입력, 저장하는 결과, state에 모두 같게 들어간다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("50"))

    await run_message({**TURN, "state": READY_STATE}, "통근 50분으로 다시 추천해줘")

    [tool_input] = run_turn_calls["tool_inputs"]
    [[result]] = run_turn_calls["results"]
    [card] = [data for event, data in run_turn_calls["events"] if event == "card"]
    assert (tool_input["work_address"], tool_input["max_commute_minutes"]) == ("강남역", 50)
    assert result["input"]["max_commute_minutes"] == 50
    assert result["resultId"] == card["resultId"]
    assert run_turn_calls["state"][0]["conditions"]["commute"] == {"maxMinutes": 50}


# ---------------------------------------------------------------------------
# 추천 뒤에 조건만 말하기 (Refs #29)
# ---------------------------------------------------------------------------
AFTER_REGION = [{"role": "ASSISTANT", "components": [{"type": REGION_CARD}]}]


def llm_without_task(minutes: str) -> IntentLLM:
    """통근 시간은 뽑았지만 작업은 못 정한 가짜 LLM을 만든다."""

    async def llm(text: str) -> Intent:
        intent = await llm_with_commute(minutes)(text)
        return intent.model_copy(update={"task": None})

    return llm


@pytest.mark.anyio
async def test_condition_only_message_reruns_recommendation(run_turn_calls, monkeypatch) -> None:
    """추천 뒤에 조건만 말하면 나머지 조건은 두고 다시 추천하고, 바뀐 조건을 저장한다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_without_task("20"))

    turn = {**TURN, "state": READY_STATE, "recentMessages": AFTER_REGION}
    await run_message(turn, "통근은 20분!")

    [tool_input] = run_turn_calls["tool_inputs"]
    assert (tool_input["work_address"], tool_input["max_commute_minutes"]) == ("강남역", 20)
    assert run_turn_calls["state"][0]["conditions"]["commute"] == {"maxMinutes": 20}
    assert run_turn_calls["answer"][0].startswith("조건을 반영했어요: 통근 20분 이내")


@pytest.mark.anyio
async def test_condition_only_message_without_region_card(run_turn_calls, monkeypatch) -> None:
    """앞에 추천이 없으면 무엇을 원하는지 모른다. 추천도 저장도 하지 않는다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_without_task("20"))

    await run_message({**TURN, "state": READY_STATE, "recentMessages": []}, "통근은 20분!")

    assert run_turn_calls["tool_inputs"] == []
    assert run_turn_calls["state"] == [READY_STATE]
    assert run_turn_calls["answer"] == [UNSUPPORTED_TEXT]


@pytest.mark.anyio
async def test_supposed_change_asks_instead_of_old_result(run_turn_calls, monkeypatch) -> None:
    """ "바꾸면?"은 예전 조건으로 추천하지 않고 묻는다. state는 그대로다(C3)."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("20"))

    turn = {**TURN, "state": READY_STATE, "recentMessages": AFTER_REGION}
    await run_message(turn, "통근 20분으로 바꾸면?")

    assert run_turn_calls["tool_inputs"] == []
    assert run_turn_calls["state"] == [READY_STATE]
    assert "통근 20분 이내 조건으로 지역 추천해줘" in run_turn_calls["answer"][0]
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "rent_types, told",
    [(["JEONSE"], True), (["MONTHLY"], False), (["JEONSE", "MONTHLY"], False)],
)
async def test_rent_limit_while_searching_jeonse(
    run_turn_calls, monkeypatch, rent_types, told
) -> None:
    """전세로 찾는 중에 월세 상한만 말하면, 추천에 쓰지 않았다고 알린다. 거래 유형은 그대로다."""
    rent = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.BUDGET_MONTHLYRENTMAXKRW,
        value="60",
        unit=Unit.MANWON,
        period=Period.NONE,
    )

    async def llm(text: str) -> Intent:
        return Intent(task=None, slots=[rent])

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
    conditions = {**READY_STATE["conditions"], "housing": {"rentTypes": rent_types}}
    turn = {**TURN, "state": {"conditions": conditions}, "recentMessages": AFTER_REGION}
    await run_message(turn, "월세는 60만원!")

    assert run_turn_calls["tool_inputs"][0]["rent_types"] == rent_types
    assert run_turn_calls["state"][0]["conditions"]["housing"] == {"rentTypes": rent_types}
    assert ("지금은 전세로 찾고 있어요" in run_turn_calls["answer"][0]) == told


@pytest.mark.anyio
async def test_run_turn_asks_when_condition_is_missing(run_turn_calls, monkeypatch) -> None:
    """조건이 부족하면 카드와 결과 없이 묻는다. 이번에 말한 조건은 저장한다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("50"))

    await run_message(TURN, "통근 50분으로 동네 추천해줘")

    assert (run_turn_calls["tool_inputs"], run_turn_calls["results"]) == ([], [[]])
    assert "card" not in [event for event, _ in run_turn_calls["events"]]
    assert run_turn_calls["events"][-1][0] == "done"
    [answer] = run_turn_calls["answer"]
    assert "보증금 상한" in answer and "직장 위치" in answer
    assert "최대 통근 시간" not in answer  # 이미 말한 것은 다시 묻지 않는다
    assert "찾았어요" not in answer
    [state] = run_turn_calls["state"]
    assert state["conditions"] == {"commute": {"maxMinutes": 50}}
    assert state["pendingQuestion"]["task"] == "RECOMMEND_REGIONS"
    assert "conditions.work.address" in state["pendingQuestion"]["paths"]
    assert "conditions.commute.maxMinutes" not in state["pendingQuestion"]["paths"]


# ---------------------------------------------------------------------------
# 부족한 조건에 답하면 이어서 추천하기 (Refs #29, REQ-013)
# ---------------------------------------------------------------------------
def say(path: SlotPath, value: str, unit: Unit = Unit.NONE) -> SlotItem:
    return SlotItem(scope=Scope.CONDITIONS, path=path, value=value, unit=unit, period=Period.NONE)


WORK = say(SlotPath.WORK_ADDRESS, "강남역")
COMMUTE = say(SlotPath.COMMUTE_MAXMINUTES, "30", Unit.MINUTES)
DEPOSIT = say(SlotPath.BUDGET_DEPOSITMAXKRW, "1000", Unit.MANWON)
RENT = say(SlotPath.BUDGET_MONTHLYRENTMAXKRW, "50", Unit.MANWON)


@pytest.fixture
def chat(run_turn_calls, monkeypatch):
    """한 턴을 실행하고 저장한 state를 돌려준다. 다음 턴에 그대로 넘겨 대화를 잇는다."""

    async def send(state: dict[str, Any], task: TaskName | None, *slots: SlotItem) -> dict:
        async def llm(text: str) -> Intent:
            return Intent(task=task, slots=list(slots))

        monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
        await run_message({**TURN, "state": state}, "테스트 문장")
        return run_turn_calls["state"][-1]

    return send


@pytest.mark.anyio
async def test_answering_missing_conditions_resumes_recommendation(run_turn_calls, chat) -> None:
    """예시 질문 → 조건을 나눠서 답함 → 추천 카드. 추천이 끝나면 질문을 비운다."""
    state = await chat({}, TaskName.RECOMMEND_REGIONS, WORK)
    state = await chat(state, None, COMMUTE)
    assert run_turn_calls["tool_inputs"] == []  # 아직 보증금과 거래 유형이 없다
    assert "conditions.commute.maxMinutes" not in state["pendingQuestion"]["paths"]

    state = await chat(state, None, DEPOSIT, RENT)

    [tool_input] = run_turn_calls["tool_inputs"]
    assert tool_input["work_address"] == "강남역"
    assert tool_input["max_commute_minutes"] == 30
    assert tool_input["max_deposit_krw"] == 10_000_000
    assert tool_input["max_monthly_rent_krw"] == 500_000
    assert [d["type"] for e, d in run_turn_calls["events"] if e == "card"] == [REGION_CARD]
    assert state["pendingQuestion"] is None


BORN = say(SlotPath.PERSON_BIRTHYEAR, "1999")
APART = say(SlotPath.PERSON_LIVESWITHPARENTS, "false")
ALONE = say(SlotPath.HOUSEHOLD_SIZE, "1")


@pytest.mark.anyio
async def test_answering_policy_questions_judges_again(run_turn_calls, chat) -> None:
    """자격을 물음 → "1999년생이고 혼자 살아" → 다시 판정하고, 답한 조건은 빼고 묻는다."""
    state = await chat({}, TaskName.JUDGE_ELIGIBILITY)
    assert "conditions.person.birthYear" in state["pendingQuestion"]["paths"]
    assert "출생연도" in run_turn_calls["answer"][-1]

    state = await chat(state, None, BORN, APART, ALONE)

    cards = [data["type"] for event, data in run_turn_calls["events"] if event == "card"]
    assert cards == [POLICY_CARD, POLICY_CARD]
    # 말하지 않은 생일은 저장하지 않는다
    assert state["conditions"] == {
        "person": {"birthYear": 1999, "livesWithParents": False},
        "household": {"size": 1},
    }
    assert state["pendingQuestion"]["paths"][0] == "conditions.asset.ownsHome"
    answer = run_turn_calls["answer"][-1]
    assert answer.startswith("조건을 반영했어요: 1999년생, 부모님과 따로 거주, 가구원 1명\n")
    assert "가구원은 1명으로 봤어요" in answer


@pytest.mark.anyio
async def test_alone_is_not_one_person_household_when_married(run_turn_calls, chat) -> None:
    """배우자가 있으면 혼자 살아도 가구원을 1명으로 저장하지 않고 묻는다."""
    saved = {"conditions": {"person": {"maritalStatus": "MARRIED"}}}
    state = await chat(saved, TaskName.JUDGE_ELIGIBILITY, APART, ALONE)

    assert "household" not in state["conditions"]
    assert "conditions.household.size" in state["pendingQuestion"]["paths"]
    assert "1명으로 봤어요" not in run_turn_calls["answer"][-1]


@pytest.mark.anyio
async def test_policy_question_stops_when_ineligible(run_turn_calls, chat) -> None:
    """두 정책 모두 맞지 않으면 더 묻지 않는다."""
    state = await chat({}, TaskName.JUDGE_ELIGIBILITY)

    state = await chat(state, None, say(SlotPath.PERSON_LIVESWITHPARENTS, "true"))

    assert state["pendingQuestion"] is None
    assert "알려 주세요" not in run_turn_calls["answer"][-1]


@pytest.mark.anyio
async def test_short_home_answer_does_not_start_recommendation(run_turn_calls, monkeypatch) -> None:
    """ "1000에 50"을 지역추천으로 뽑아도 자격 확인을 잇고, 예산으로 저장하지 않는다."""

    async def llm(text: str) -> Intent:
        return Intent(task=TaskName.RECOMMEND_REGIONS, slots=[DEPOSIT, RENT])

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
    pending = {"task": "JUDGE_ELIGIBILITY", "paths": ["conditions.lease.depositKrw"]}
    await run_message({**TURN, "state": {"pendingQuestion": pending}}, "1000에 50")

    [state] = run_turn_calls["state"]
    assert state["conditions"] == {"lease": {"depositKrw": 10_000_000, "monthlyRentKrw": 500_000}}
    assert state["pendingQuestion"]["task"] == "JUDGE_ELIGIBILITY"
    cards = [data["type"] for event, data in run_turn_calls["events"] if event == "card"]
    assert cards == [POLICY_CARD]


@pytest.mark.anyio
async def test_unrelated_message_keeps_pending_question(run_turn_calls, chat) -> None:
    """작업도 답도 아닌 말이면 질문을 남겨 둔다. 그다음에 답해도 이어진다."""
    asked = await chat({}, TaskName.RECOMMEND_REGIONS, WORK)

    assert await chat(asked, None) == asked
    assert run_turn_calls["answer"][-1] == UNSUPPORTED_TEXT


@pytest.mark.anyio
@pytest.mark.parametrize("task", [TaskName.JUDGE_ELIGIBILITY, TaskName.ASK_RISK_REPORT])
async def test_other_task_clears_pending_question(chat, task: TaskName) -> None:
    """다른 작업을 말하면 앞 질문을 버린다. 답할 수 없는 작업이어도 같다."""
    asked = await chat({}, TaskName.RECOMMEND_REGIONS, WORK)

    pending = (await chat(asked, task))["pendingQuestion"]
    # 자격 확인은 자기 질문을 새로 남긴다
    assert (pending or {}).get("task") == (task if task == TaskName.JUDGE_ELIGIBILITY else None)


@pytest.mark.anyio
async def test_rejected_answer_keeps_pending_question(run_turn_calls, chat) -> None:
    """물어본 조건에 범위를 벗어난 값을 답하면 질문을 남긴다. 고쳐 말하면 이어진다."""
    asked = await chat({}, TaskName.RECOMMEND_REGIONS, WORK, DEPOSIT, RENT)
    too_long = say(SlotPath.COMMUTE_MAXMINUTES, "200", Unit.MINUTES)

    rejected = await chat(asked, None, too_long)
    assert rejected == asked
    assert "10분에서 120분" in run_turn_calls["answer"][-1]

    done = await chat(rejected, None, COMMUTE)
    assert len(run_turn_calls["tool_inputs"]) == 1
    assert done["pendingQuestion"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("housing, assumed", [(None, True), ({"rentTypes": ["MONTHLY"]}, False)])
async def test_run_turn_records_assumed_rent_type(run_turn_calls, housing, assumed) -> None:
    """거래 유형을 코드가 월세로 정하면 답변에는 쓰지 않고 저장하는 결과에만 남긴다."""
    state = {"conditions": {**READY_STATE["conditions"], "housing": housing}}

    await run_message({**TURN, "state": state}, "동네 추천해줘")

    [result] = run_turn_calls["results"][0]
    codes = [a["reason_code"] for a in result["output"]["assumptions"]]
    assert ("ADAPTER_DERIVED_MONTHLY_RENT" in codes) == assumed
    assert "거래 유형" not in run_turn_calls["answer"][0]


@pytest.mark.anyio
async def test_run_turn_reports_error_when_tool_fails(run_turn_calls, monkeypatch) -> None:
    """Tool이 실패하면 성공 답변 없이 error로 끝난다(C5)."""

    async def broken_tool(*args: Any) -> None:
        raise RuntimeError("Tool 장애")

    monkeypatch.setattr(agent, "run_tool", broken_tool)

    await run_message({**TURN, "state": READY_STATE}, "동네 추천해줘")

    assert (run_turn_calls["complete"], run_turn_calls["fail"]) == ([], [("t_1", "turn-token")])
    assert [event for event, _ in run_turn_calls["events"]] == ["error"]


@pytest.mark.anyio
async def test_run_turn_explains_invalid_condition(run_turn_calls, monkeypatch) -> None:
    """받을 수 없는 값이면 실패가 아니라 안내로 끝난다. 그 값은 저장하지 않는다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("5"))

    await run_message({**TURN, "state": READY_STATE}, "통근 5분으로 다시 추천해줘")

    assert "10분에서 120분" in run_turn_calls["answer"][0]
    assert "반영했어요" not in run_turn_calls["answer"][0]
    assert run_turn_calls["state"] == [READY_STATE]
    assert (run_turn_calls["results"], run_turn_calls["fail"]) == ([[]], [])
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_run_turn_keeps_other_conditions_when_work_is_unknown(
    run_turn_calls, monkeypatch
) -> None:
    """직장 위치를 찾지 못해도 함께 말한 다른 조건은 저장한다."""
    work = SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.WORK_ADDRESS,
        value="판교역",
        unit=Unit.NONE,
        period=Period.NONE,
    )

    async def llm(text: str) -> Intent:
        commute = (await llm_with_commute("50")(text)).slots
        return Intent(task=TaskName.RECOMMEND_REGIONS, slots=[work, *commute])

    async def out_of_range(*args: Any) -> None:
        raise HousingAddressOutOfRangeError

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
    monkeypatch.setattr(agent, "run_tool", out_of_range)

    await run_message({**TURN, "state": READY_STATE}, "판교역까지 50분으로 추천해줘")

    [answer] = run_turn_calls["answer"]
    assert "통근 50분 이내" in answer and "서울에 있는 직장만" in answer
    assert "판교" not in answer
    conditions = run_turn_calls["state"][0]["conditions"]
    assert conditions["work"] == {"address": "강남역"}
    assert conditions["commute"] == {"maxMinutes": 50}


# ---------------------------------------------------------------------------
# 새 대화 시작 카드 제출 (Refs #25)
# ---------------------------------------------------------------------------
# 화면이 실제로 보내는 모양(jipge-frontend conditions.ts readStartConditions). 비운 칸은 null이다
START_CARD = {
    "region": {"sigunguCodes": ["11680"]},
    "budget": {
        "depositMaxKrw": 10_000_000,
        "monthlyRentMaxKrw": 600_000,
        "maintenanceFeeMaxKrw": None,
    },
    "housing": {"rentTypes": ["MONTHLY"], "buildingTypes": ["OFFICETEL"], "areaBands": None},
}
EMPTY_CARD = {group: dict.fromkeys(values) for group, values in START_CARD.items()}


async def run_start(state: dict[str, Any], conditions: dict[str, Any]) -> None:
    turn_input = OnboardingInput(
        type="onboarding", conditions=conditions, expectedStateVersion=TURN["stateVersion"]
    )
    await _run_turn("key", {**TURN, "state": state}, turn_input)


@pytest.mark.anyio
async def test_start_card_saves_conditions_without_llm_or_tool(run_turn_calls, monkeypatch) -> None:
    """카드 조건을 저장하고 알려 준다. LLM과 Tool은 부르지 않는다."""

    def must_not_call() -> None:
        raise AssertionError("카드 제출에는 LLM을 쓰지 않는다")

    monkeypatch.setattr(agent, "get_intent_llm", must_not_call)

    await run_start({}, START_CARD)

    assert run_turn_calls["state"] == [
        {
            "conditions": {
                "region": {"sigunguCodes": ["11680"]},
                "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
                "housing": {"rentTypes": ["MONTHLY"], "buildingTypes": ["OFFICETEL"]},
            }
        }
    ]
    [answer] = run_turn_calls["answer"]
    assert answer.startswith(
        "조건을 저장했어요: 희망 지역 강남구, 보증금 1,000만 원 이하, 월세 60만 원 이하, "
        "거래 유형 월세, 주택 유형 오피스텔\n\n"
    )
    assert (run_turn_calls["tool_inputs"], run_turn_calls["results"]) == ([], [[]])
    assert {event for event, _ in run_turn_calls["events"]} == {"token", "done"}
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_start_card_keeps_profile_and_clears_emptied_value(run_turn_calls) -> None:
    """프로필에서 온 다른 조건은 그대로 두고, 카드에서 지운 값만 지운다."""
    state = {
        "conditions": {
            "budget": {"depositMaxKrw": 20_000_000, "maintenanceFeeMaxKrw": 70_000},
            "income": {"householdMonthlyKrw": 2_000_000},
        },
        "shownResults": [],
    }

    await run_start(state, START_CARD)

    [saved] = run_turn_calls["state"]
    assert saved["conditions"]["budget"] == {
        "depositMaxKrw": 10_000_000,
        "monthlyRentMaxKrw": 600_000,
        "maintenanceFeeMaxKrw": None,
    }
    assert saved["conditions"]["income"] == {"householdMonthlyKrw": 2_000_000}
    assert saved["shownResults"] == []


@pytest.mark.anyio
async def test_empty_start_card_keeps_state(run_turn_calls) -> None:
    """빈 카드를 내면 state가 그대로다. null만 더해 버전이 오르지 않게 한다."""
    await run_start({"conditions": {}}, EMPTY_CARD)

    assert run_turn_calls["state"] == [{"conditions": {}}]
    assert run_turn_calls["answer"][0].startswith("조건 없이 시작할게요.")


@pytest.mark.anyio
async def test_start_card_conditions_are_used_by_next_message(run_turn_calls, monkeypatch) -> None:
    """카드에서 저장한 조건이 다음 질문의 추천 입력에 들어간다(REQ-011)."""
    await run_start({"conditions": {"work": {"address": "강남역"}}}, START_CARD)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("40"))

    await run_message({**TURN, "state": run_turn_calls["state"][0]}, "40분 안으로 추천해줘")

    [tool_input] = run_turn_calls["tool_inputs"]
    assert tool_input["max_deposit_krw"] == 10_000_000
    assert tool_input["rent_types"] == ["MONTHLY"]
    assert tool_input["building_types"] == ["OFFICETEL"]


@pytest.fixture
def accepted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """턴 접수 API를 부를 수 있게 하고, Spring에 보낸 input을 모은다."""
    inputs: list[dict[str, Any]] = []

    async def fake_accept(
        conversation_id: str, message_id: str, input_: dict, jwt: str | None, **guest: Any
    ):
        inputs.append(input_)
        return {**TURN, "subject": {"type": "MEMBER", "id": "1"}}

    async def nothing(*args: Any) -> None:
        return None

    monkeypatch.setattr(agent.spring, "accept_turn", fake_accept)
    monkeypatch.setattr(agent, "start_events", nothing)
    monkeypatch.setattr(agent, "_run_turn", nothing)
    return inputs


def post_turn(client: TestClient, turn_input: dict[str, Any]) -> Response:
    return client.post(
        "/ai/v1/conversations/c_1/turns", json={"clientMessageId": "m_1", "input": turn_input}
    )


@pytest.mark.parametrize(
    "turn_input",
    [
        {"type": "message", "text": "안녕"},
        {"type": "onboarding", "conditions": START_CARD, "expectedStateVersion": 0},
    ],
    ids=["질문", "시작-카드"],
)
def test_create_turn_passes_input_to_spring(client, accepted, turn_input) -> None:
    """화면이 보낸 input을 그대로 Spring에 넘긴다."""
    assert post_turn(client, turn_input).status_code == 202
    assert accepted == [turn_input]


@pytest.mark.parametrize(
    "conditions",
    [
        {"budget": {"depositMaxKrw": -1}},
        {"budget": {"depositMaxKrw": "1000"}},
        {"region": {"sigunguCodes": ["41135"]}},
        {"housing": {"rentTypes": []}},
        {"housing": {"areaBands": ["BIG"]}},
        {"income": {"householdMonthlyKrw": 3_000_000}},
    ],
    ids=["음수", "글자", "서울-밖", "빈-목록", "없는-값", "카드에-없는-소득"],
)
def test_create_turn_rejects_invalid_start_card(client, accepted, conditions) -> None:
    """잘못된 카드는 Spring에 접수하기 전에 422로 막는다. 질문 횟수도 줄지 않는다."""
    turn_input = {"type": "onboarding", "conditions": conditions, "expectedStateVersion": 0}

    assert post_turn(client, turn_input).status_code == 422
    assert accepted == []


@pytest.mark.parametrize(
    "headers, ip",
    [
        ({"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "198.51.100.1"}, "203.0.113.7"),
        ({"X-Forwarded-For": "198.51.100.1"}, "testclient"),
    ],
    ids=["Nginx", "직접-접속"],
)
def test_create_turn_passes_guest_to_spring(client, accepted, monkeypatch, headers, ip) -> None:
    """비회원 ID와 IP를 넘긴다. 사용자가 꾸밀 수 있는 X-Forwarded-For는 쓰지 않는다."""
    sent: list[Any] = []

    async def fake_accept(*args: Any, guest_id: str | None, client_ip: str | None):
        sent.append((args[3], guest_id, client_ip))
        return {**TURN, "subject": {"type": "GUEST", "id": "g_1"}}

    monkeypatch.setattr(agent.spring, "accept_turn", fake_accept)
    client.cookies.set(spring.get_spring_settings().guest_cookie_name, "g_1")
    client.headers.update(headers)

    assert post_turn(client, {"type": "message", "text": "안녕"}).status_code == 202
    assert sent == [(None, "g_1", ip)]


@pytest.mark.parametrize(
    "status, code, retry_after",
    [(429, "QUOTA_EXCEEDED", "3600"), (410, "GUEST_EXPIRED", None)],
)
def test_guest_rejection_reaches_screen(
    client, accepted, monkeypatch, status, code, retry_after
) -> None:
    """오류 코드와 다시 질문할 수 있는 시각(Retry-After)이 화면까지 간다."""

    async def rejected(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise spring.SpringError(status, code, "안내 문구", retry_after)

    monkeypatch.setattr(agent.spring, "accept_turn", rejected)
    response = post_turn(client, {"type": "message", "text": "안녕"})

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert response.json()["message"] == "안내 문구"
    assert response.headers.get("Retry-After") == retry_after


@pytest.fixture
def started(accepted, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """이벤트 시작과 AI 실행을 부른 순서대로 모은다. 재전송이면 이벤트가 있다고 본다."""
    calls: list[str] = []

    async def fake_start(*args: Any) -> None:
        calls.append("start_events")

    async def fake_run(*args: Any) -> None:
        calls.append("run_turn")

    async def events_exist(key: str) -> bool:
        return True

    monkeypatch.setattr(agent, "wait_for_events", events_exist)
    monkeypatch.setattr(agent, "start_events", fake_start)
    monkeypatch.setattr(agent, "_run_turn", fake_run)
    return calls


@pytest.mark.parametrize(
    "extra, expected",
    [
        ({"replayed": True}, []),
        ({"replayed": False}, ["start_events", "run_turn"]),
        ({}, ["start_events", "run_turn"]),
    ],
    ids=["재전송", "새-턴", "필드-없음"],
)
def test_replayed_turn_does_not_run_again(client, started, monkeypatch, extra, expected) -> None:
    """재전송이면 AI를 다시 실행하지 않고 처음과 같은 202를 준다(NFR-029)."""

    async def fake_accept(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {**TURN, "subject": {"type": "GUEST", "id": "g_1"}, **extra}

    monkeypatch.setattr(agent.spring, "accept_turn", fake_accept)
    response = post_turn(client, {"type": "message", "text": "안녕"})

    assert response.status_code == 202
    assert response.json() == {"turnId": "t_1", "eventsUrl": "/ai/v1/turns/t_1/events"}
    assert started == expected


@pytest.mark.parametrize("report_works", [True, False], ids=["보고-성공", "보고-실패"])
def test_turn_is_failed_when_events_cannot_start(
    client, started, monkeypatch, report_works
) -> None:
    """이벤트를 시작하지 못하면 턴을 실패로 끝내고 503을 준다. AI는 실행하지 않는다."""
    failed: list[str] = []

    async def broken_start(*args: Any) -> None:
        raise UpstreamUnavailableError()

    async def fake_fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        failed.append(turn_id)
        if not report_works:
            raise spring.SpringError(503, "UPSTREAM_UNAVAILABLE", "안내 문구")

    monkeypatch.setattr(agent, "start_events", broken_start)
    monkeypatch.setattr(agent.spring, "fail_turn", fake_fail)
    response = post_turn(client, {"type": "message", "text": "안녕"})

    assert (response.status_code, response.json()["code"]) == (503, "UPSTREAM_UNAVAILABLE")
    assert (failed, started) == (["t_1"], [])


# ---------------------------------------------------------------------------
# 공고 찾기: 이번 문장에서 말한 구로 찾고, 조건은 저장하지 않는다 (Refs #30, REQ-028)
# ---------------------------------------------------------------------------
@pytest.mark.anyio
@pytest.mark.parametrize(("district", "codes"), [("강서구", ["11500"]), (None, [])])
async def test_find_notices_uses_only_district_in_message(
    run_turn_calls, monkeypatch, district: str | None, codes: list[str]
) -> None:
    """예전에 저장된 구(마포구)는 쓰지 않는다. 공고가 없어도 턴은 정상으로 끝난다."""
    tool_inputs = []

    class FakeNoticeTool:
        args_schema = get_tool("policy_search_notices").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            tool_inputs.append(tool_input)
            return ToolResult[Any](
                status="NO_RESULT",
                data={"notices": [], "passages": []},
                missing_fields=[],
                warnings=[],
                assumptions=[],
                basis={"evaluation_date": tool_input["execution_context"]["evaluation_date"]},
                rule_version=None,
                data_version=None,
            )

    async def llm(text: str) -> Intent:
        slot = {"scope": "conditions", "path": "region.sigunguCodes", "value": district}
        slots = [SlotItem(**slot, unit="NONE", period="NONE")] if district else []
        return Intent(task=TaskName.FIND_NOTICES, slots=slots)

    monkeypatch.setattr(tool_runner, "get_tool", lambda name: FakeNoticeTool())
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
    state = {"conditions": {"region": {"sigunguCodes": ["11440"]}}}

    await run_message({**TURN, "state": state}, "공고 찾아줘")

    assert [tool_input["district_codes"] for tool_input in tool_inputs] == [codes]
    # 찾은 공고가 없으면 카드도 저장할 결과도 없다. 조건을 더 묻지도 않는다
    assert run_turn_calls["results"] == [[]]
    assert {event for event, _ in run_turn_calls["events"]} == {"token", "done"}
    [answer] = run_turn_calls["answer"]
    assert ("강서구만 따로 모집하는 공고는 없어요" in answer) == bool(codes)
    [saved_state] = run_turn_calls["state"]
    offered = TaskName.FIND_NOTICES if codes else TaskName.JUDGE_ELIGIBILITY
    assert saved_state == {**state, "pendingQuestion": {"task": offered, "paths": []}}
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_same_notices_are_not_called_new(run_turn_calls, monkeypatch) -> None:
    """ "비슷한 공고 더 찾아 줘"에 같은 공고가 나오면 새로 찾은 것처럼 말하지 않는다."""
    notice = {
        "notice_id": "notice_1",
        "policy_id": None,
        "title": "행복주택 모집공고",
        "district": None,
        "sigungu_code": None,
        "apply_start": "2027-01-11",
        "apply_end": "2027-01-13",
        "apply_status": "UPCOMING",
        "is_previous": False,
        "expected_next_month": None,
        "url": "https://example.com/notice/1",
    }

    async def fake_run_tool(*args: Any) -> tool_runner.ToolRun:
        result = {
            "status": "OK",
            "data": {"notices": [notice]},
            "basis": {"evaluation_date": "2027-01-01"},
            "missing_fields": [],
        }
        return tool_runner.ToolRun(result, {"district_codes": []}, called=True)

    monkeypatch.setattr(agent, "run_tool", fake_run_tool)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(TaskName.FIND_NOTICES))

    await run_message(TURN, "공고 찾아줘")
    [card] = [data for event, data in run_turn_calls["events"] if event == "card"]
    summary = {key: card[key] for key in ("type", "resultId", "fallbackText")}
    messages = [{"role": "ASSISTANT", "components": [summary]}]
    await run_message({**TURN, "recentMessages": messages}, "비슷한 공고 더 찾아 줘")

    first, second = run_turn_calls["answer"]
    assert first.startswith("서울 전체에서 공고를 찾았어요")
    assert second == SAME_NOTICES_TEXT


NOTICE_TITLE = "행복주택 모집공고"
NOTICE_PASSAGES = [
    {
        "notice_id": "n_1",
        "notice_title": NOTICE_TITLE,
        "source_title": NOTICE_TITLE,
        "page": page,
        "clause": None,
        "content": "만 19세 이상 39세 이하",
        "url": f"https://example.com/{page}",
    }
    for page in (3, 4)
]


@pytest.fixture
def notice_text(monkeypatch) -> dict[str, Any]:
    """공고 검색과 답변 LLM을 가짜로 바꾼다. 값을 바꾸면 다른 답이나 실패를 흉내 낼 수 있다."""
    fake: dict[str, Any] = {
        "passages": NOTICE_PASSAGES,
        "answer": NoticeAnswer(passages=[2, 2], ranks=[], answer="LLM 요약이에요."),
        "searches": [],
        "questions": [],
    }

    async def fake_search(question: str, top_k: int, evaluation_date: Any) -> tool_runner.ToolRun:
        fake["searches"].append((question, top_k))
        result = {"status": "OK", "data": {"passages": fake["passages"]}, "missing_fields": []}
        return tool_runner.ToolRun(result, {"operation": "SEARCH_PASSAGES"}, called=True)

    async def llm(question: str, passages: list[dict[str, Any]]) -> NoticeAnswer:
        fake["questions"].append(question)
        if isinstance(fake["answer"], Exception):
            raise fake["answer"]
        return fake["answer"]

    monkeypatch.setattr(agent, "search_notice_text", fake_search)
    monkeypatch.setattr(agent, "get_notice_llm", lambda: llm)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(TaskName.SEARCH_NOTICE_TEXT))
    return fake


@pytest.mark.anyio
async def test_notice_text_question_answers_without_card_or_result(
    run_turn_calls, notice_text
) -> None:
    """요약과 쓴 문단의 링크를 보낸다. 카드와 저장 결과는 없고 조건도 그대로다(공통 계약 7.4절)."""
    summary = f"공고 1건: {NOTICE_TITLE}(서울 전체, 접수 예정)"
    messages = [
        {"role": "ASSISTANT", "components": [{"type": "NoticeListCard", "fallbackText": summary}]}
    ]
    turn = {**TURN, "state": SAVED_STATE, "recentMessages": messages}

    await run_message(turn, "이 공고 신청 자격 알려 줘")

    question = f"{NOTICE_TITLE} 이 공고 신청 자격 알려 줘"
    assert notice_text["searches"] == [(question, 10)]
    assert notice_text["questions"] == [question]
    [answer] = run_turn_calls["answer"]
    assert answer.startswith("LLM 요약이에요.")
    assert answer.count("https://example.com/4") == 1
    assert "https://example.com/3" not in answer
    assert run_turn_calls["results"] == [[]]
    assert run_turn_calls["state"] == [SAVED_STATE]
    assert [event for event, _ in run_turn_calls["events"] if event == "card"] == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error", [ValueError("UNKNOWN_MONEY"), TimeoutError(), LLMCallLimitError(), None]
)
async def test_notice_answer_points_to_source_without_summary(
    run_turn_calls, notice_text, monkeypatch, error
) -> None:
    """요약을 쓸 수 없거나 LLM이 꺼져 있으면(None) 원문 위치를 안내하고 정상으로 끝낸다."""
    if error:
        notice_text["answer"] = error
    else:
        monkeypatch.setattr(agent, "get_notice_llm", lambda: None)
    await run_message(TURN, "행복주택 공고 신청 자격 알려 줘")
    [answer] = run_turn_calls["answer"]
    assert answer.startswith(NO_SUMMARY_TEXT)
    assert f"출처: {NOTICE_TITLE}\n" in answer
    assert "만 19세" not in answer
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
@pytest.mark.parametrize("found", [True, False])
async def test_notice_answer_says_nothing_was_found(run_turn_calls, notice_text, found) -> None:
    """찾은 문단이 없거나, 찾았어도 그 안에 답이 없으면 찾지 못했다고 말한다."""
    notice_text["answer"] = NoticeAnswer(passages=[], ranks=[], answer="")
    if not found:
        notice_text["passages"] = []
    await run_message(TURN, "행복주택 공고에 주차비 나와 있어?")
    assert run_turn_calls["answer"] == [NO_PASSAGE_TEXT]
    assert len(notice_text["questions"]) == int(found)


@pytest.mark.anyio
async def test_notice_text_question_asks_which_notice(run_turn_calls, monkeypatch) -> None:
    """ "이 공고"가 어느 공고인지 모르면 찾지 않고 묻는다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(TaskName.SEARCH_NOTICE_TEXT))
    await run_message(TURN, "이 공고 신청 자격 알려 줘")
    assert run_turn_calls["answer"][0].startswith("어느 공고인지")


# ---------------------------------------------------------------------------
# 가정 질문
# ---------------------------------------------------------------------------
def suppose(path: SlotPath, value: str, unit: Unit = Unit.NONE) -> SlotItem:
    return SlotItem(scope=Scope.WHAT_IF, path=path, value=value, unit=unit, period=Period.NONE)


@pytest.mark.anyio
@pytest.mark.parametrize("task", [TaskName.SIMULATE_ELIGIBILITY, TaskName.JUDGE_ELIGIBILITY])
async def test_what_if_sends_own_card_and_keeps_state(run_turn_calls, monkeypatch, task) -> None:
    """가정 결과는 WhatIfResultCard로 보내고 isWhatIf로 저장한다. state는 그대로다(C3)."""
    slots = [
        say(SlotPath.LEASE_MONTHLYRENTKRW, "50", Unit.MANWON),
        suppose(SlotPath.LEASE_MONTHLYRENTKRW, "65", Unit.MANWON),
    ]

    async def llm(text: str) -> Intent:
        return Intent(task=task, slots=slots)

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)

    await run_message({**TURN, "state": SAVED_STATE}, "지금 월세 50인데 65로 올리면 지원돼?")

    [card] = [data for event, data in run_turn_calls["events"] if event == "card"]
    [[result]] = run_turn_calls["results"]
    assert card["type"] == "WhatIfResultCard"
    assert result["isWhatIf"] is True
    assert result["tool"] == "judge_eligibility"
    assert result["resultId"] == card["resultId"]
    # 월세를 내고 있으니 거래 유형도 월세로 채운다
    assert result["input"]["lease"] == {
        "monthly_rent_krw": 500_000,
        "tenure_type": "MONTHLY_RENT",
    }
    assert run_turn_calls["state"] == [SAVED_STATE]
    assert "저장된 조건은 바꾸지 않았어요." in run_turn_calls["answer"][0]


@pytest.mark.anyio
async def test_real_judgment_is_not_what_if(run_turn_calls, monkeypatch) -> None:
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(TaskName.JUDGE_ELIGIBILITY))
    await run_message(TURN, "청년월세 지원 받을 수 있어?")
    assert run_turn_calls["results"][0][0]["isWhatIf"] is False


@pytest.mark.anyio
async def test_what_if_without_value_asks_what_changes(run_turn_calls, monkeypatch) -> None:
    """ "월급이 오르면?"처럼 얼마인지 모르면 판정하지 않고 묻는다."""
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_returning(TaskName.SIMULATE_ELIGIBILITY)
    )
    await run_message({**TURN, "state": SAVED_STATE}, "월급이 오르면 지원 못 받아?")

    assert run_turn_calls["answer"] == [ASK_SUPPOSED_TEXT]
    assert run_turn_calls["results"] == [[]]
    assert run_turn_calls["state"] == [SAVED_STATE]


# ---------------------------------------------------------------------------
# 위험분석 시작: 회원에게 입력 카드만 보낸다 (Refs #26, REQ-042)
# ---------------------------------------------------------------------------
MEMBER_TURN = {**TURN, "state": SAVED_STATE}


def sent_cards(calls: dict[str, list[Any]]) -> list[dict[str, Any]]:
    return [data for event, data in calls["events"] if event == "card"]


@pytest.mark.anyio
async def test_member_gets_risk_input_card(run_turn_calls, monkeypatch) -> None:
    """입력 카드에는 결과 ID가 없어야 한다. 있으면 Spring이 완료 보고를 거절한다."""
    reports = []

    async def fake_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        reports.append(report)
        return {"assistantMessageId": "m_1", "stateVersion": 3}

    monkeypatch.setattr(spring, "complete_turn", fake_complete)
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_returning(TaskName.START_RISK_ANALYSIS)
    )

    await run_message(MEMBER_TURN, "이 집 등기부 위험한지 봐 줘")

    [card] = sent_cards(run_turn_calls)
    [report] = reports
    assert (card["type"], card["resultId"]) == ("RiskReviewCard", None)
    assert card["props"] == {"documentId": None, "status": None, "expiresAt": None}
    assert report["components"] == [card]
    assert report["results"] == []
    assert report["state"] == SAVED_STATE
    assert report["trace"]["tools"] == []
    assert report["assistantMessage"] == RISK_INPUT_TEXT
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_guest_gets_login_guide_without_card(run_turn_calls, monkeypatch) -> None:
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_returning(TaskName.START_RISK_ANALYSIS)
    )
    turn = {**MEMBER_TURN, "subject": {"type": "GUEST", "id": "g_1"}}

    await run_message(turn, "이 집 등기부 위험한지 봐 줘")

    assert run_turn_calls["answer"] == [RISK_LOGIN_TEXT]
    assert sent_cards(run_turn_calls) == []


# ---------------------------------------------------------------------------
# 위험분석 보고서 질문: 이 대화의 최근 보고서를 읽어 답한다 (Refs #26, REQ-044)
# ---------------------------------------------------------------------------
REPORT_ID = "res_01JEXAMPAAAAAAAAAAAAAAAAAA"
REPORT_STATE = {
    **SAVED_STATE,
    "shownResults": [{"componentId": "cmp_1", "resultId": REPORT_ID, "type": "RiskReportCard"}],
}
REPORT_TURN = {**MEMBER_TURN, "state": REPORT_STATE}
REPORT_DATA = {
    "address_masked": "마포구 월드컵로",
    "overall_level_label": "확인 필요",
    "summary": "확인이 필요한 항목이 1건 있어요.",
    "findings": [],
    "unchecked_items": [],
    "notices": [],
}


@pytest.fixture
def report_calls(monkeypatch) -> list[tuple[Any, ...]]:
    """보고서 조회를 가짜로 바꾸고 받은 인자를 모은다."""
    calls: list[tuple[Any, ...]] = []

    async def fake_get(report_id, sections, member_id, evaluation_date) -> tool_runner.ToolRun:
        calls.append((report_id, sections, member_id))
        result = {"status": "OK", "data": REPORT_DATA, "missing_fields": []}
        return tool_runner.ToolRun(result, {"source_result_id": report_id}, called=True)

    monkeypatch.setattr(agent, "get_risk_report", fake_get)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(TaskName.ASK_RISK_REPORT))
    return calls


@pytest.mark.anyio
async def test_report_question_is_answered_without_card(run_turn_calls, report_calls) -> None:
    await run_message(REPORT_TURN, "근저당이 왜 확인 필요야?")

    assert report_calls == [(REPORT_ID, ["FINDING:MORTGAGE"], "1")]
    assert "마포구 월드컵로" in run_turn_calls["answer"][0]
    assert sent_cards(run_turn_calls) == []
    assert run_turn_calls["results"] == [[]]
    assert run_turn_calls["state"] == [REPORT_STATE]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("turn", "answer"),
    [
        (MEMBER_TURN, NO_REPORT_TEXT),
        ({**REPORT_TURN, "subject": {"type": "GUEST", "id": "g_1"}}, RISK_LOGIN_TEXT),
    ],
    ids=["보고서-없음", "비회원"],
)
async def test_report_is_not_read(run_turn_calls, report_calls, turn, answer) -> None:
    await run_message(turn, "확인 필요가 왜 나왔어?")
    assert run_turn_calls["answer"] == [answer]
    assert report_calls == []


@pytest.mark.anyio
async def test_report_failure_is_told(run_turn_calls, report_calls, monkeypatch) -> None:
    """실패를 숨기거나 보고서 내용을 지어내지 않는다(C5)."""

    async def broken(*args: Any) -> None:
        raise ExternalAPIError("지금은 보고서를 불러올 수 없어요.")

    monkeypatch.setattr(agent, "get_risk_report", broken)
    await run_message(REPORT_TURN, "확인 필요가 왜 나왔어?")
    assert run_turn_calls["answer"] == ["지금은 보고서를 불러올 수 없어요."]
    assert run_turn_calls["events"][-1][0] == "done"


LAW_PASSAGES = [
    {
        "law_name": "주택임대차보호법",
        "article": article,
        "title": "보증금",
        "text": "원문",
        "url": f"https://www.law.go.kr/{article}",
    }
    for article in ("제3조의2", "제8조")
]


@pytest.fixture
def report_llm(report_calls, monkeypatch) -> dict[str, Any]:
    """법령 검색과 답변 LLM을 가짜로 바꾼다. 값을 바꾸면 실패를 흉내 낼 수 있다."""
    fake: dict[str, Any] = {"law_error": None, "llm_error": None, "questions": [], "laws": None}

    async def fake_search(question: str, evaluation_date: Any) -> tool_runner.ToolRun:
        fake["questions"].append(question)
        if fake["law_error"]:
            raise fake["law_error"]
        result = {"status": "OK", "data": {"passages": LAW_PASSAGES}, "missing_fields": []}
        return tool_runner.ToolRun(result, {}, called=True)

    async def llm(question: str, data: Any, laws: list[dict[str, Any]]) -> ReportAnswer:
        fake["questions"].append(question)
        fake["laws"] = laws
        if fake["llm_error"]:
            raise fake["llm_error"]
        notes = [LawNote(number=2, explanation="조항 설명이에요.")] * 2 if laws else []
        return ReportAnswer(laws=notes, answer="LLM 설명이에요.")

    monkeypatch.setattr(agent, "search_law", fake_search)
    monkeypatch.setattr(agent, "get_report_llm", lambda: llm)
    return fake


@pytest.mark.anyio
async def test_report_answer_uses_llm_and_selected_law(run_turn_calls, report_llm) -> None:
    await run_message(REPORT_TURN, "보증금 3억 원인데 근저당 괜찮아?")

    [answer] = run_turn_calls["answer"]
    assert "LLM 설명이에요." in answer
    assert answer.count("제8조(보증금)") == 1
    assert "제3조의2" not in answer
    # 금액은 검색에도 LLM에도 보내지 않는다
    assert report_llm["questions"] == ["보증금 인데 근저당 괜찮아?"] * 2


@pytest.mark.anyio
@pytest.mark.parametrize("error", [ExternalAPIError(), TimeoutError()])
async def test_law_failure_still_answers_from_report(run_turn_calls, report_llm, error) -> None:
    report_llm["law_error"] = error
    await run_message(REPORT_TURN, "근저당 괜찮아?")
    assert report_llm["laws"] == []
    assert "LLM 설명이에요." in run_turn_calls["answer"][0]
    assert NO_LAW_TEXT in run_turn_calls["answer"][0]


@pytest.mark.anyio
@pytest.mark.parametrize("error", [ValueError("BANNED"), TimeoutError(), LLMCallLimitError()])
async def test_llm_failure_uses_fixed_answer(run_turn_calls, report_llm, error) -> None:
    report_llm["llm_error"] = error
    await run_message(REPORT_TURN, "근저당 괜찮아?")
    assert REPORT_DATA["summary"] in run_turn_calls["answer"][0]
    assert run_turn_calls["events"][-1][0] == "done"


# ---------------------------------------------------------------------------
# 지역추천 → 공고 찾기: 추천한 동네의 구로 공고를 찾는다 (Refs #30, REQ-022, REQ-028)
# ---------------------------------------------------------------------------
DISTRICT_NOTICE = {
    "notice_id": "notice_1",
    "policy_id": None,
    "title": "청년안심주택 모집공고",
    "district": "동대문구",
    "sigungu_code": "11230",
    "apply_start": "2026-12-31",
    "apply_end": "2027-01-05",
    "apply_status": "OPEN",
    "is_previous": False,
    "expected_next_month": None,
    "url": "https://example.com/notice/1",
}


@pytest.fixture
def linked(run_turn_calls, monkeypatch) -> dict[str, Any]:
    """추천과 공고를 함께 요청한 문장. setup으로 추천 결과와 공고 결과, 공고 오류를 바꾼다."""
    setup: dict[str, Any] = {
        "regions": None,
        "notices": [DISTRICT_NOTICE],
        "notice_error": None,
        "notice_inputs": [],
    }
    housing = load_mock_result("housing_recommend_regions")

    class FakeHousing:
        args_schema = get_tool("housing_recommend_regions").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            if setup["regions"] is None:
                return ToolResult[Any](**housing)
            data = {**housing["data"], "regions": setup["regions"]}
            return ToolResult[Any](**{**housing, "status": "NO_RESULT", "data": data})

    class FakeNotices:
        args_schema = get_tool("policy_search_notices").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            setup["notice_inputs"].append(tool_input)
            if setup["notice_error"]:
                raise setup["notice_error"]
            basis = {"evaluation_date": tool_input["execution_context"]["evaluation_date"]}
            data = {"notices": setup["notices"], "passages": []}
            status = "OK" if setup["notices"] else "NO_RESULT"
            empty = {"missing_fields": [], "warnings": [], "assumptions": []}
            versions = {"rule_version": None, "data_version": None}
            return ToolResult[Any](status=status, data=data, basis=basis, **empty, **versions)

    async def llm(text: str) -> Intent:
        # 공고를 먼저 말한 문장이다. 그래도 추천을 먼저 실행해야 한다
        return Intent(
            task=TaskName.FIND_NOTICES, extra_tasks=[TaskName.RECOMMEND_REGIONS], slots=[]
        )

    fakes = {"housing_recommend_regions": FakeHousing(), "policy_search_notices": FakeNotices()}
    monkeypatch.setattr(tool_runner, "get_tool", fakes.__getitem__)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)
    return setup


def card_types(calls: dict[str, list[Any]]) -> list[str]:
    return [data["type"] for event, data in calls["events"] if event == "card"]


@pytest.mark.anyio
async def test_notices_are_found_in_recommended_districts(run_turn_calls, linked) -> None:
    """추천한 동네의 구를 겹치지 않게 넘긴다. 카드 2개와 결과 2개를 같은 순서로 저장한다."""
    await run_message({**TURN, "state": READY_STATE}, "공고 찾아줘. 동네도 추천해주고")

    # 목업의 동네 3개는 모두 동대문구다
    assert [item["district_codes"] for item in linked["notice_inputs"]] == [["11230"]]
    assert card_types(run_turn_calls) == [REGION_CARD, "NoticeListCard"]
    [results] = run_turn_calls["results"]
    assert [item["tool"] for item in results] == ["recommend_regions", "search_notices"]
    assert "동대문구의 공고도 찾아봤어요" in run_turn_calls["answer"][0]
    # 추천한 구를 사용자가 말한 희망 지역으로 저장하지 않는다
    assert run_turn_calls["state"] == [READY_STATE]
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
@pytest.mark.parametrize("error", [ExternalAPIError("DB 장애"), RuntimeError("예상 못한 오류")])
async def test_region_card_stays_when_notices_fail(run_turn_calls, linked, error) -> None:
    """공고만 실패하면 추천은 그대로 저장하고, 공고를 찾지 못했다고 알린다."""
    linked["notice_error"] = error

    await run_message({**TURN, "state": READY_STATE}, "동네 추천하고 공고도 찾아줘")

    assert card_types(run_turn_calls) == [REGION_CARD]
    [results] = run_turn_calls["results"]
    assert [item["tool"] for item in results] == ["recommend_regions"]
    assert NOTICES_FAILED_TEXT in run_turn_calls["answer"][0]
    assert run_turn_calls["fail"] == []
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_no_notice_card_when_district_has_none(run_turn_calls, linked) -> None:
    """추천한 구에 공고가 없으면 추천 카드만 보내고, 공고가 없다고 알린다."""
    linked["notices"] = []

    await run_message({**TURN, "state": READY_STATE}, "동네 추천하고 공고도 찾아줘")

    assert card_types(run_turn_calls) == [REGION_CARD]
    [results] = run_turn_calls["results"]
    assert [item["tool"] for item in results] == ["recommend_regions"]
    assert "동대문구만 따로 모집하는 공고는 없어요" in run_turn_calls["answer"][0]
    assert "공고도 찾아봤어요" not in run_turn_calls["answer"][0]  # 구 이름을 두 번 말하지 않는다
    assert run_turn_calls["state"][0]["pendingQuestion"] == {"task": "FIND_NOTICES", "paths": []}


@pytest.mark.anyio
async def test_notices_are_not_searched_without_region(run_turn_calls, linked) -> None:
    """추천 결과가 없으면 서울 전체로 넓혀 찾지 않는다(agent-runtime 6절)."""
    linked["regions"] = []

    await run_message({**TURN, "state": READY_STATE}, "동네 추천하고 공고도 찾아줘")

    assert linked["notice_inputs"] == []
    assert card_types(run_turn_calls) == [REGION_CARD]
    assert NO_REGION_TEXT in run_turn_calls["answer"][0]


@pytest.mark.anyio
async def test_missing_condition_is_asked_before_notices(run_turn_calls, linked) -> None:
    """추천 조건이 부족하면 조건을 묻고, 공고는 아직 찾지 않았다고 알린다."""
    await run_message(TURN, "동네 추천하고 공고도 찾아줘")

    assert linked["notice_inputs"] == []
    assert card_types(run_turn_calls) == []
    assert WAIT_REGION_TEXT in run_turn_calls["answer"][0]
    assert run_turn_calls["state"][0]["pendingQuestion"]["task"] == "RECOMMEND_REGIONS"


@pytest.mark.anyio
async def test_unlinked_request_is_told(run_turn_calls, monkeypatch) -> None:
    """아직 잇지 못하는 작업을 말없이 빠뜨리지 않는다."""

    async def llm(text: str) -> Intent:
        extra = [TaskName.JUDGE_ELIGIBILITY]
        return Intent(task=TaskName.RECOMMEND_REGIONS, extra_tasks=extra, slots=[])

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)

    await run_message({**TURN, "state": READY_STATE}, "동네 추천하고 지원금도 알려줘")

    assert card_types(run_turn_calls) == [REGION_CARD]
    assert "지원정책 자격 확인" in run_turn_calls["answer"][0]


# 맡을 작업이 없는 말은 LLM이 맥락에 맞게 답한다 (Refs #31)
def general_llm(calls: list[str], error: Exception | None = None) -> GeneralLLM:
    async def llm(question: str, recent_messages: list[dict[str, Any]] | None) -> GeneralAnswer:
        calls.append(question)
        if error:
            raise error
        return GeneralAnswer(kind=GeneralKind.OUT_OF_SCOPE, answer="저녁 메뉴는 고르기 어려워요.")

    return llm


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error, expected",
    [
        (None, "저녁 메뉴는 고르기 어려워요."),
        (ValueError("UNKNOWN_NUMBER"), UNSUPPORTED_TEXT),
        (LLMCallLimitError(), UNSUPPORTED_TEXT),
    ],
    ids=["성공", "검사-탈락", "하루-상한"],
)
async def test_no_task_is_answered_by_general_llm(
    run_turn_calls, monkeypatch, error: Exception | None, expected: str
) -> None:
    """성공하면 LLM의 답을, 실패하면 고정 안내를 보낸다. 상세한 금액은 LLM에 보내지 않는다."""
    questions: list[str] = []
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(None))
    monkeypatch.setattr(agent, "get_general_llm", lambda: general_llm(questions, error))

    await run_message({**TURN, "state": READY_STATE}, "월급 300만원인데 저녁 뭐 먹지?")

    assert run_turn_calls["answer"] == [expected]
    assert run_turn_calls["state"] == [READY_STATE]
    assert run_turn_calls["fail"] == []
    assert len(questions) == 1 and "300" not in questions[0]


@pytest.mark.anyio
async def test_general_llm_gets_recent_messages(run_turn_calls, monkeypatch) -> None:
    """앞에 이어서 한 말을 알아듣게 Spring이 준 최근 대화를 함께 넘긴다."""
    messages = [{"role": "USER", "content": "확정일자가 뭐야?", "components": []}]
    got: list[Any] = []

    async def llm(question: str, recent_messages: list[dict[str, Any]] | None) -> GeneralAnswer:
        got.append(recent_messages)
        return GeneralAnswer(kind=GeneralKind.UNCLEAR, answer="무엇을 도와드릴까요?")

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(None))
    monkeypatch.setattr(agent, "get_general_llm", lambda: llm)

    await run_message({**TURN, "recentMessages": messages}, "그건 어디서 받아?")

    assert got == [messages]


@pytest.mark.anyio
async def test_general_llm_is_skipped_when_intent_llm_failed(run_turn_calls, monkeypatch) -> None:
    questions: list[str] = []
    monkeypatch.setattr(agent, "get_intent_llm", lambda: broken_llm)
    monkeypatch.setattr(agent, "get_general_llm", lambda: general_llm(questions))

    await run_message({**TURN, "state": READY_STATE}, "오늘 날씨 어때?")

    assert run_turn_calls["answer"] == [UNSUPPORTED_TEXT]
    assert questions == []


# ---------------------------------------------------------------------------
# 공고가 없을 때 다음 할 일을 제안하고 "응"으로 이어 가기 (Refs #29, D-10)
# ---------------------------------------------------------------------------
@pytest.fixture
def talk(run_turn_calls, linked, monkeypatch):
    """문장마다 LLM이 뽑을 (작업, 구)를 정해 한 턴씩 잇는다. 목록에 없는 말은 작업이 없다."""
    linked["notices"] = []
    meanings = {
        "강서구 공고 찾아줘": (TaskName.FIND_NOTICES, "강서구"),
        "공고 찾아줘": (TaskName.FIND_NOTICES, None),
        "동대문구 지원정책 알려줘": (TaskName.FIND_NOTICES, None),  # LLM이 구를 빠뜨렸다
        "부산 공고 찾아줘": (TaskName.FIND_NOTICES, None),
        "수원시랑 강서구 공고 찾아줘": (TaskName.FIND_NOTICES, "강서구"),
    }

    async def llm(text: str) -> Intent:
        task, district = meanings.get(text, (None, None))
        slots = [say(SlotPath.REGION_SIGUNGUCODES, district)] if district else []
        if "수원시" in text:
            slots.append(say(SlotPath.REGION_SIGUNGUCODES, "수원시"))
        return Intent(task=task, slots=slots)

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm)

    async def send(*texts: str) -> list[str]:
        state: dict[str, Any] = {}
        for text in texts:
            await run_message({**TURN, "state": state}, text)
            state = run_turn_calls["state"][-1]
        return run_turn_calls["answer"]

    return send


def searched(linked: dict[str, Any]) -> list[list[str]]:
    return [item["district_codes"] for item in linked["notice_inputs"]]


@pytest.mark.anyio
async def test_yes_searches_all_seoul(run_turn_calls, linked, talk) -> None:
    await talk("강서구 공고 찾아줘", "응")
    assert searched(linked) == [["11500"], []]


@pytest.mark.anyio
async def test_district_dropped_by_llm_is_still_searched(run_turn_calls, linked, talk) -> None:
    """LLM이 구를 빠뜨려도 서울 전체가 아니라 말한 구에서 찾는다."""
    [answer] = await talk("동대문구 지원정책 알려줘")
    assert searched(linked) == [["11230"]]
    assert "동대문구만 따로 모집하는 공고는 없어요" in answer


@pytest.mark.anyio
async def test_no_ends_offer(run_turn_calls, linked, talk) -> None:
    answers = await talk("강서구 공고 찾아줘", "아니요", "응")
    assert answers[1] == DECLINED_TEXT
    assert searched(linked) == [["11500"]]  # 거절한 뒤의 "응"에는 찾지 않는다
    assert run_turn_calls["state"][1]["pendingQuestion"] is None


@pytest.mark.anyio
async def test_offer_lasts_one_turn(linked, talk) -> None:
    await talk("강서구 공고 찾아줘", "음 글쎄", "응")
    assert searched(linked) == [["11500"]]


@pytest.mark.anyio
async def test_yes_after_no_notice_in_seoul_checks_policies(
    run_turn_calls, linked, talk, monkeypatch
) -> None:
    fake = tool_runner.get_tool
    monkeypatch.setattr(
        tool_runner,
        "get_tool",
        lambda name: get_tool(name) if name == "policy_judge_eligibility" else fake(name),
    )
    await talk("공고 찾아줘", "응")
    assert card_types(run_turn_calls) == [POLICY_CARD]


@pytest.mark.anyio
async def test_outside_seoul_is_not_answered_with_seoul_notices(
    run_turn_calls, linked, talk
) -> None:
    linked["notices"] = [DISTRICT_NOTICE]
    answers = await talk("부산 공고 찾아줘")
    assert answers == [OUTSIDE_TEXT]
    assert searched(linked) == []
    assert card_types(run_turn_calls) == []
    await talk("부산 공고 찾아줘", "네")
    assert searched(linked) == [[]]


@pytest.mark.anyio
async def test_outside_and_seoul_district_searches_only_seoul(linked, talk) -> None:
    [answer] = await talk("수원시랑 강서구 공고 찾아줘")
    assert answer.startswith(SEOUL_ONLY_TEXT)
    assert searched(linked) == [["11500"]]


@pytest.mark.anyio
async def test_citywide_notices_are_not_shown_as_district_notices(
    run_turn_calls, linked, talk
) -> None:
    """Tool이 서울 전체 공고만 주면 카드도 결과도 없이 제안만 한다. "응"이라고 하면 보여 준다."""
    linked["notices"] = [{**DISTRICT_NOTICE, "district": None, "sigungu_code": None}]

    answers = await talk("강서구 공고 찾아줘")
    assert answers[0].endswith("서울 전체에서 신청할 수 있는 공고를 찾아드릴까요?")
    assert card_types(run_turn_calls) == []
    assert run_turn_calls["results"] == [[]]

    await talk("강서구 공고 찾아줘", "응")
    assert card_types(run_turn_calls) == ["NoticeListCard"]


@pytest.mark.anyio
async def test_recommended_district_without_notices_shows_no_notice_card(
    run_turn_calls, linked
) -> None:
    linked["notices"] = [{**DISTRICT_NOTICE, "district": None, "sigungu_code": None}]

    await run_message({**TURN, "state": READY_STATE}, "동네 추천하고 공고도 찾아줘")

    assert card_types(run_turn_calls) == [REGION_CARD]
    assert "찾아드릴까요?" in run_turn_calls["answer"][0]


@pytest.mark.anyio
async def test_yes_after_unread_answer_does_not_loop(run_turn_calls, monkeypatch) -> None:
    """자격 확인에서 나이로 답한 뒤 "응"이라고 해도 LLM에 맡기지 않고 물은 조건을 다시 알려 준다."""
    questions: list[str] = []
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_returning(None))
    monkeypatch.setattr(agent, "get_general_llm", lambda: general_llm(questions))
    asked = agent.make_pending(TaskName.JUDGE_ELIGIBILITY, ["conditions.person.birthDate"])
    state: dict[str, Any] = {"conditions": {}, "pendingQuestion": asked}

    for text in ("30세", "응"):
        await run_message({**TURN, "state": state}, text)
        state = run_turn_calls["state"][-1]

    assert "태어난 연도" in run_turn_calls["answer"][0]
    assert "출생연도" in run_turn_calls["answer"][1]
    assert questions == []
    assert state["pendingQuestion"] == asked  # 이어서 "1998년생이야"라고 답할 수 있다
