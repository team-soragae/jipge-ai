"""Agent 대화 API 테스트. Spring·Valkey·LLM은 가짜로 대신한다. 서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/api/test_agent.py -v
"""

from typing import Any

import pytest

from app.agent.intent import Intent, IntentLLM, TaskName
from app.api import agent
from app.api.agent import UNSUPPORTED_TEXT, _run_turn, _split_tokens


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
    calls: dict[str, list[Any]] = {"events": [], "complete": [], "fail": []}

    async def fake_publish(key: str, event: str, data: dict[str, Any]) -> None:
        calls["events"].append((event, data))

    async def fake_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        calls["complete"].append((turn_id, turn_token))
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

    await _run_turn("key", TURN, text)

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
