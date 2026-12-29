"""탭 실행 API 테스트 (Refs #19). Valkey와 Spring은 가짜 함수로 바꾼다."""

from typing import Any

import pytest

from app.api import runs
from app.clients import spring

URL = "/ai/v1/tools/recommend_regions/runs"
BODY = {"clientRunId": "r_1", "input": {}}
SUBJECT = {"type": "MEMBER", "id": "1"}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """실행 이벤트와 Spring 호출을 모은다."""
    calls: dict[str, list[Any]] = {"events": [], "accept": [], "complete": []}

    async def fake_subject(token: str | None) -> dict[str, str]:
        return SUBJECT

    async def fake_accept(jwt: str | None) -> dict[str, Any]:
        calls["accept"].append(jwt)
        return {"runToken": "run-token", "subject": SUBJECT}

    async def fake_complete(report: dict[str, Any], run_token: str | None = None) -> dict:
        calls["complete"].append((report["subject"], run_token))
        return {"resultIds": [report["results"][0]["resultId"]]}

    async def fake_start_run(message: str) -> tuple[str, str]:
        calls["events"].append("status")
        return "run_test", "run:run_test:events"

    async def fake_publish(key: str, event: str, data: dict[str, Any]) -> None:
        calls["events"].append(event)

    monkeypatch.setattr(runs, "subject_from_jwt", fake_subject)
    monkeypatch.setattr(runs.spring, "accept_run", fake_accept)
    monkeypatch.setattr(runs.spring, "complete_run", fake_complete)
    monkeypatch.setattr(runs, "start_run", fake_start_run)
    monkeypatch.setattr(runs, "publish_event", fake_publish)
    return calls


def _login(client) -> None:
    client.cookies.set(spring.get_spring_settings().session_cookie_name, "user-jwt")


def test_run_returns_accepted_run_token_on_complete(client, calls) -> None:
    _login(client)

    response = client.post(URL, json=BODY)

    assert response.status_code == 202
    assert calls["accept"] == ["user-jwt"]
    assert calls["complete"] == [(SUBJECT, "run-token")]
    assert calls["events"] == ["status", "done"]


def test_run_is_not_started_when_spring_rejects(client, calls, monkeypatch) -> None:
    # 약관 동의 전 회원. Spring 오류가 같은 코드로 화면에 가고, 실행 이벤트는 만들지 않는다
    async def rejected(jwt: str | None) -> dict[str, Any]:
        raise spring.SpringError(403, "TERMS_REQUIRED", "약관 동의가 필요합니다")

    monkeypatch.setattr(runs.spring, "accept_run", rejected)
    _login(client)

    response = client.post(URL, json=BODY)

    assert response.status_code == 403
    assert response.json()["code"] == "TERMS_REQUIRED"
    assert calls["events"] == []
    assert calls["complete"] == []
