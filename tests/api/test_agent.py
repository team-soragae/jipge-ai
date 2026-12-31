"""Agent 대화 API 테스트. Spring·Valkey·LLM은 가짜로 대신한다. 서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/api/test_agent.py -v
"""

from typing import Any

import pytest

from app.agent import tool_runner
from app.agent.intent import Intent, IntentLLM, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.api import agent
from app.api.agent import UNSUPPORTED_TEXT, _run_turn, _split_tokens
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


# ---------------------------------------------------------------------------
# _run_turn: 의도 → 카드 → 문장 → 완료 보고
# ---------------------------------------------------------------------------
TURN = {"turnId": "t_1", "turnToken": "turn-token", "stateVersion": 3, "state": {}}


def llm_returning(task: TaskName) -> IntentLLM:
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
        ("동네 추천해줘", llm_returning(TaskName.ASK_RISK_REPORT), None),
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

    await _run_turn("key", {**TURN, "state": READY_STATE}, text)

    events = run_turn_calls["events"]
    cards = [data["type"] for event, data in events if event == "card"]
    answer = "".join(data["text"] for event, data in events if event == "token")
    assert cards == ([expected_card] if expected_card else [])
    assert (answer == UNSUPPORTED_TEXT) == (expected_card is None)
    assert events[-1][0] == "done"


# 접수 때 받은 턴 토큰을 완료·실패 보고에 돌려준다 (Refs #19)
@pytest.mark.anyio
async def test_run_turn_reports_complete_with_turn_token(run_turn_calls) -> None:
    await _run_turn("key", TURN, "안녕")

    assert run_turn_calls["complete"] == [("t_1", "turn-token")]
    assert run_turn_calls["fail"] == []
    assert run_turn_calls["events"][-1][0] == "done"


@pytest.mark.anyio
async def test_run_turn_reports_fail_with_turn_token(run_turn_calls, monkeypatch) -> None:
    async def broken_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        raise RuntimeError("완료 보고 실패")

    monkeypatch.setattr(agent.spring, "complete_turn", broken_complete)

    await _run_turn("key", TURN, "안녕")

    assert run_turn_calls["fail"] == [("t_1", "turn-token")]
    assert run_turn_calls["events"][-1][0] == "error"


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

    await _run_turn("key", {**TURN, "state": SAVED_STATE}, "이제 월급이 300이야. 지원돼?")

    assert run_turn_calls["state"] == [
        {
            "conditions": {
                "budget": {"depositMaxKrw": 10_000_000},
                "income": {"householdMonthlyKrw": 3_000_000},
            },
            "shownResults": [{"resultId": "res_1"}],
            "pendingQuestion": None,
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
    """가정이면 LLM이 실제 조건으로 뽑아도 state가 그대로다(C3)."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_income(task))

    await _run_turn("key", {**TURN, "state": SAVED_STATE}, text)

    assert run_turn_calls["state"] == [SAVED_STATE]


@pytest.mark.anyio
@pytest.mark.parametrize("state", [{}, {"conditions": None}, {"conditions": {}}])
async def test_run_turn_saves_first_condition(run_turn_calls, monkeypatch, state) -> None:
    """저장된 조건이 하나도 없어도 첫 조건을 저장한다."""
    monkeypatch.setattr(
        agent, "get_intent_llm", lambda: llm_with_income(TaskName.JUDGE_ELIGIBILITY)
    )

    await _run_turn("key", {**TURN, "state": state}, "월급 300인데 지원돼?")

    assert run_turn_calls["state"] == [
        {"conditions": {"income": {"householdMonthlyKrw": 3_000_000}}}
    ]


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

    await _run_turn("key", {**TURN, "state": READY_STATE}, "통근 50분으로 다시 추천해줘")

    [tool_input] = run_turn_calls["tool_inputs"]
    [[result]] = run_turn_calls["results"]
    [card] = [data for event, data in run_turn_calls["events"] if event == "card"]
    assert (tool_input["work_address"], tool_input["max_commute_minutes"]) == ("강남역", 50)
    assert result["input"]["max_commute_minutes"] == 50
    assert result["resultId"] == card["resultId"]
    assert run_turn_calls["state"][0]["conditions"]["commute"] == {"maxMinutes": 50}


@pytest.mark.anyio
async def test_run_turn_asks_when_condition_is_missing(run_turn_calls, monkeypatch) -> None:
    """조건이 부족하면 카드와 결과 없이 묻는다. 이번에 말한 조건은 저장한다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("50"))

    await _run_turn("key", TURN, "통근 50분으로 동네 추천해줘")

    assert (run_turn_calls["tool_inputs"], run_turn_calls["results"]) == ([], [[]])
    assert "card" not in [event for event, _ in run_turn_calls["events"]]
    assert run_turn_calls["events"][-1][0] == "done"
    [answer] = run_turn_calls["answer"]
    assert "보증금 상한" in answer and "직장 위치" in answer
    assert "최대 통근 시간" not in answer  # 이미 말한 것은 다시 묻지 않는다
    assert "찾았어요" not in answer
    assert run_turn_calls["state"] == [{"conditions": {"commute": {"maxMinutes": 50}}}]


@pytest.mark.anyio
@pytest.mark.parametrize("housing, told", [(None, True), ({"rentTypes": ["MONTHLY"]}, False)])
async def test_run_turn_tells_assumed_rent_type(run_turn_calls, housing, told) -> None:
    """거래 유형을 코드가 월세로 정했을 때만 알린다."""
    state = {"conditions": {**READY_STATE["conditions"], "housing": housing}}

    await _run_turn("key", {**TURN, "state": state}, "동네 추천해줘")

    assert ("월세로 찾았어요" in run_turn_calls["answer"][0]) == told


@pytest.mark.anyio
async def test_run_turn_reports_error_when_tool_fails(run_turn_calls, monkeypatch) -> None:
    """Tool이 실패하면 성공 답변 없이 error로 끝난다(C5)."""

    async def broken_tool(*args: Any) -> None:
        raise RuntimeError("Tool 장애")

    monkeypatch.setattr(agent, "run_tool", broken_tool)

    await _run_turn("key", {**TURN, "state": READY_STATE}, "동네 추천해줘")

    assert (run_turn_calls["complete"], run_turn_calls["fail"]) == ([], [("t_1", "turn-token")])
    assert [event for event, _ in run_turn_calls["events"]] == ["error"]


@pytest.mark.anyio
async def test_run_turn_explains_invalid_condition(run_turn_calls, monkeypatch) -> None:
    """받을 수 없는 값이면 실패가 아니라 안내로 끝난다. 그 값은 저장하지 않는다."""
    monkeypatch.setattr(agent, "get_intent_llm", lambda: llm_with_commute("5"))

    await _run_turn("key", {**TURN, "state": READY_STATE}, "통근 5분으로 다시 추천해줘")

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

    await _run_turn("key", {**TURN, "state": READY_STATE}, "판교역까지 50분으로 추천해줘")

    [answer] = run_turn_calls["answer"]
    assert "통근 50분 이내" in answer and "서울에 있는 직장만" in answer
    assert "판교" not in answer
    conditions = run_turn_calls["state"][0]["conditions"]
    assert conditions["work"] == {"address": "강남역"}
    assert conditions["commute"] == {"maxMinutes": 50}
