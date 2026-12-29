"""Agent 대화 API 테스트. Valkey·서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/api/test_agent.py -v
"""

from typing import Any

import pytest

from app.api import agent
from app.api.agent import _split_tokens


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


# ----------------------------------------------------------------------------
# 턴 실행: 접수 때 받은 턴 토큰을 완료·실패 보고에 돌려준다 (Refs #19)
# ----------------------------------------------------------------------------
TURN = {"turnId": "t_1", "turnToken": "turn-token", "stateVersion": 3, "state": {}}


@pytest.fixture
def run_turn_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Valkey와 Spring을 가짜로 바꾸고, 보낸 이벤트와 보고를 모은다."""
    calls: dict[str, list[Any]] = {"events": [], "complete": [], "fail": []}

    async def fake_publish(key: str, event: str, data: dict[str, Any]) -> None:
        calls["events"].append(event)

    async def fake_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        calls["complete"].append((turn_id, turn_token))
        return {"assistantMessageId": "m_1", "stateVersion": 4}

    async def fake_fail(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
        calls["fail"].append((turn_id, turn_token))

    monkeypatch.setattr(agent, "publish_event", fake_publish)
    monkeypatch.setattr(agent.spring, "complete_turn", fake_complete)
    monkeypatch.setattr(agent.spring, "fail_turn", fake_fail)
    monkeypatch.setattr(agent, "TOKEN_DELAY_SECONDS", 0)
    return calls


@pytest.mark.anyio
async def test_run_turn_reports_complete_with_turn_token(run_turn_calls) -> None:
    await agent._run_turn("key", TURN, "안녕")

    assert run_turn_calls["complete"] == [("t_1", "turn-token")]
    assert run_turn_calls["fail"] == []
    assert run_turn_calls["events"][-1] == "done"


@pytest.mark.anyio
async def test_run_turn_reports_fail_with_turn_token(run_turn_calls, monkeypatch) -> None:
    async def broken_complete(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict:
        raise RuntimeError("완료 보고 실패")

    monkeypatch.setattr(agent.spring, "complete_turn", broken_complete)

    await agent._run_turn("key", TURN, "안녕")

    assert run_turn_calls["fail"] == [("t_1", "turn-token")]
    assert run_turn_calls["events"][-1] == "error"
