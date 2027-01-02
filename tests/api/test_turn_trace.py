"""턴 trace가 보고에 들어가는지, 민감한 값이 없는지 확인한다 (Refs #33). LLM·Spring은 가짜다."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.agent import tool_runner
from app.agent import trace as trace_module
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.llm_limit import LLMCallLimitError
from app.agent.tool_runner import ToolRun
from app.agent.trace import TurnTrace
from app.api import agent
from app.api.agent import MessageInput, OnboardingInput, _run_turn
from app.core.exceptions import JipgeError
from app.core.llm_log import LLMLog, record_search
from app.schemas.tool_result import ToolResult
from app.tools.base import Domain, make_tool
from app.tools.mock_results import load_mock_result
from app.tools.registry import get_tool

STATE = {
    "conditions": {
        "work": {"address": "비밀역 7번 출구"},
        "commute": {"maxMinutes": 40},
        "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
        "housing": {"rentTypes": ["MONTHLY"]},
        "income": {"householdMonthlyKrw": 3_123_456},
        "asset": {"totalKrw": 98_765_432},
    }
}
TEXT = "가족 몰래 알아보는 중인데 동네 추천해줘"
PRIVATE = ["비밀역", "새직장역", "3123456", "4567890", "98765432", "몰래"]


def slot(path: SlotPath, value: str, scope: Scope = Scope.CONDITIONS) -> SlotItem:
    return SlotItem(scope=scope, path=path, value=value, unit=Unit.NONE, period=Period.NONE)


@pytest.fixture
def reports(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict[str, Any]]]:
    """Spring에 보낸 완료·실패 보고 본문을 모은다."""
    sent: dict[str, list[dict[str, Any]]] = {"complete": [], "fail": []}

    class FakeHousingTool:
        args_schema = get_tool("housing_recommend_regions").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            return ToolResult[Any](**load_mock_result("housing_recommend_regions"))

    async def publish(*args: Any) -> None:
        pass

    async def complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict[str, Any]:
        sent["complete"].append(report)
        return {"assistantMessageId": "m_1", "stateVersion": 2}

    async def fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        sent["fail"].append(report)

    monkeypatch.setattr(tool_runner, "get_tool", lambda name: FakeHousingTool())
    monkeypatch.setattr(agent, "publish_event", publish)
    monkeypatch.setattr(agent.spring, "complete_turn", complete)
    monkeypatch.setattr(agent.spring, "fail_turn", fail)
    monkeypatch.setattr(agent, "TOKEN_DELAY_SECONDS", 0)
    return sent


def use_llm(monkeypatch: pytest.MonkeyPatch, intent: Intent | None) -> None:
    async def llm(text: str) -> Intent:
        assert intent is not None
        return intent

    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm if intent else None)


async def run(turn_input: Any = None, state: dict[str, Any] = STATE) -> None:
    turn = {"turnId": "t_1", "turnToken": "x", "stateVersion": 1, "state": state}
    await _run_turn("key", turn, turn_input or MessageInput(type="message", text=TEXT))


@pytest.mark.anyio
async def test_trace_describes_turn_without_private_values(reports, monkeypatch) -> None:
    """무엇을 골라 실행했는지는 남고, 주소·소득·자산 값과 질문 원문은 남지 않는다."""
    slots = [
        slot(SlotPath.COMMUTE_MAXMINUTES, "50"),
        slot(SlotPath.WORK_ADDRESS, "새직장역"),
        slot(SlotPath.INCOME_HOUSEHOLDMONTHLYKRW, "4567890", Scope.WHAT_IF),
        slot(SlotPath.REGION_SIGUNGUCODES, "서울"),  # 구 이름이 아니라 버린다
    ]
    use_llm(monkeypatch, Intent(task=TaskName.RECOMMEND_REGIONS, slots=slots))

    await run()

    [report] = reports["complete"]
    trace = report["trace"]
    assert trace["llm"] == {
        "source": "llm",
        "fallbackReason": None,
        "task": "RECOMMEND_REGIONS",
        "extraTasks": [],
        "slots": [
            {"scope": "conditions", "path": "commute.maxMinutes", "value": 50},
            {"scope": "conditions", "path": "work.address", "masked": True},
            {"scope": "whatIf", "path": "income.householdMonthlyKrw", "masked": True},
        ],
        "droppedPaths": ["conditions.region.sigunguCodes"],
    }
    assert trace["conditionsAfter"] == {
        "commute.maxMinutes": 50,
        "budget.depositMaxKrw": 10_000_000,
        "budget.monthlyRentMaxKrw": 600_000,
        "housing.rentTypes": ["MONTHLY"],
    }
    assert trace["maskedPathsAfter"] == [
        "asset.totalKrw",
        "income.householdMonthlyKrw",
        "work.address",
    ]
    assert trace["maskedPathsChanged"] == ["work.address"]
    [tool] = trace["tools"]
    assert (tool["name"], tool["called"]) == ("housing_recommend_regions", True)
    assert tool["resultId"] == report["components"][0]["resultId"]
    assert trace["failedStage"] is None
    saved = json.dumps(trace, ensure_ascii=False)
    assert [word for word in PRIVATE if word in saved] == []
    assert report["timings"]["totalMs"] >= 0


@pytest.mark.anyio
async def test_trace_records_keyword_fallback(reports, monkeypatch) -> None:
    """LLM 대신 키워드로 분류했으면 이유가 남는다."""
    use_llm(monkeypatch, None)

    await run()

    llm = reports["complete"][0]["trace"]["llm"]
    assert (llm["source"], llm["fallbackReason"]) == ("keyword", "NO_KEY")


@pytest.mark.anyio
async def test_trace_records_missing_conditions(reports, monkeypatch) -> None:
    """조건이 부족해 Tool을 부르지 않았으면 무엇이 부족했는지 남긴다."""
    use_llm(monkeypatch, None)

    await run(state={})

    [tool] = reports["complete"][0]["trace"]["tools"]
    assert (tool["called"], tool["status"], tool["resultId"]) == (False, "NEED_MORE_INFO", None)
    assert "conditions.work.address" in tool["missing"]
    assert tool["latencyMs"] is None  # 부르지 않았으니 걸린 시간도 없다


@pytest.mark.anyio
async def test_failed_turn_keeps_trace_without_message(reports, monkeypatch) -> None:
    """실패한 단계와 오류 종류만 남긴다. 오류 문구에는 사용자가 말한 값이 섞일 수 있다."""
    use_llm(monkeypatch, None)

    async def broken(*args: Any) -> None:
        raise RuntimeError("비밀역을 찾지 못함")

    monkeypatch.setattr(agent, "run_tool", broken)

    await run()

    trace = reports["fail"][0]["trace"]
    assert (trace["failedStage"], trace["errorType"]) == ("TOOL", "RuntimeError")
    assert [tool["name"] for tool in trace["tools"]] == ["housing_recommend_regions"]
    assert trace["conditionsAfter"] is None  # 실패한 턴은 조건을 저장하지 않는다
    assert "비밀역" not in json.dumps(trace, ensure_ascii=False)


@pytest.mark.anyio
async def test_call_limit_fails_turn(reports, monkeypatch) -> None:
    """하루 호출 상한에 걸리면 답하지 않고 턴을 실패로 끝낸다. Spring이 질문 횟수를 돌려준다."""
    events: list[tuple[str, dict[str, Any]]] = []

    async def publish(key: str, event: str, data: dict[str, Any]) -> None:
        events.append((event, data))

    async def blocked(text: str) -> Intent:
        raise LLMCallLimitError

    monkeypatch.setattr(agent, "publish_event", publish)
    monkeypatch.setattr(agent, "get_intent_llm", lambda: blocked)

    await run()

    [(event, data)] = events
    assert (event, data["code"], data["partial"]) == ("error", "UPSTREAM_UNAVAILABLE", False)
    assert reports["complete"] == []
    [report] = reports["fail"]
    assert report["code"] == "UPSTREAM_UNAVAILABLE"
    trace = report["trace"]
    assert (trace["failedStage"], trace["errorType"]) == ("INTENT", "LLMCallLimitError")


@pytest.mark.anyio
async def test_start_card_has_no_llm(reports) -> None:
    """시작 카드 제출은 LLM도 Tool도 쓰지 않는다. 저장한 조건은 남긴다."""
    card = {"type": "onboarding", "expectedStateVersion": 1}
    card["conditions"] = {"budget": {"depositMaxKrw": 5_000_000}}

    await run(OnboardingInput.model_validate(card), state={})

    trace = reports["complete"][0]["trace"]
    assert (trace["llm"], trace["tools"], trace["llmCalls"]) == (None, [], [])
    assert (trace["v"], trace["searches"]) == (2, [])
    assert trace["conditionsAfter"] == {"budget.depositMaxKrw": 5_000_000}


@pytest.mark.anyio
async def test_broken_trace_does_not_break_answer(reports, monkeypatch) -> None:
    """기록을 만들다 실패해도 답변은 정상으로 끝난다."""
    use_llm(monkeypatch, None)

    def broken(self: TurnTrace, *args: Any) -> None:
        raise KeyError("비밀역")

    monkeypatch.setattr(TurnTrace, "_build", broken)

    await run()

    assert reports["fail"] == []
    assert reports["complete"][0]["trace"] == {"v": 2, "traceError": "KeyError"}


@pytest.mark.parametrize("end", ["finished", "rejected", "stopped"])
def test_tool_latency_is_recorded(monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    """Tool이 끝나든, 조건을 거절하든, 도중에 멈추든 걸린 시간이 남는다."""
    now = 10.0
    monkeypatch.setattr(trace_module, "time", SimpleNamespace(monotonic=lambda: now))
    trace = TurnTrace(state={}, llm_log=LLMLog())

    trace.start_tool("housing_recommend_regions")
    now = 12.5
    if end == "finished":
        run = ToolRun(result={"status": "OK", "missing_fields": []}, called=True, saved_input={})
        trace.finish_tool(run, "r_1")
    elif end == "rejected":
        trace.fail_tool(JipgeError())
    if end != "stopped":
        now = 20.0  # 끝난 뒤 답변을 보낸 시간은 더하지 않는다
    built = trace.build(error=TimeoutError() if end == "stopped" else None)

    assert [tool["latencyMs"] for tool in built["tools"]] == [2500]


def test_tools_are_recorded_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tool을 차례로 부르면 순서대로 남고, 걸린 시간이 섞이지 않는다."""
    now = 10.0
    monkeypatch.setattr(trace_module, "time", SimpleNamespace(monotonic=lambda: now))
    trace = TurnTrace(state={}, llm_log=LLMLog())
    run = ToolRun(result={"status": "OK", "missing_fields": []}, called=True, saved_input={})

    trace.start_tool("housing_recommend_regions")
    now = 11.0
    trace.finish_tool(run, "r_1")
    now = 15.0  # 두 Tool 사이의 시간은 어느 쪽에도 더하지 않는다
    trace.start_tool("policy_judge_eligibility")
    now = 15.5
    built = trace.build(error=TimeoutError())

    tools = [(tool["name"], tool["status"], tool["latencyMs"]) for tool in built["tools"]]
    assert tools == [
        ("housing_recommend_regions", "OK", 1000),
        ("policy_judge_eligibility", "STARTED", 500),
    ]


@pytest.mark.anyio
async def test_search_inside_tool_reaches_trace(reports, monkeypatch) -> None:
    """Tool 안에서 남긴 검색 기록이 턴 trace에 들어간다."""

    class Input(BaseModel):
        pass

    async def search(req: Input) -> Input:
        record_search(domain="policy", operation="search_notices", scores=[0.9], source_ids=["A"])
        return req

    tool = make_tool(search, name="policy_test", description="시험", domain=Domain.POLICY)

    async def answer(*args: Any) -> tuple[str, dict[str, Any]]:
        await tool.ainvoke({})
        return "답변", STATE

    monkeypatch.setattr(agent, "_answer_message", answer)

    await run()

    [found] = reports["complete"][0]["trace"]["searches"]
    assert (found["count"], found["topScore"], found["sourceIds"]) == (1, 0.9, ["A"])
