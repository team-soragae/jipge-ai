"""탭 실행 API 테스트 (Refs #19). Valkey와 Spring은 가짜 함수로 바꾼다."""

from typing import Any

import pytest

from app.agent import tool_runner
from app.api import runs
from app.clients import spring
from app.domains.housing.service import HousingDataUnavailableError
from app.domains.housing.workplace import HousingAddressOutOfRangeError
from app.schemas.tool_result import ToolResult
from app.tools.mock_results import load_mock_result
from app.tools.registry import get_tool

URL = "/ai/v1/tools/recommend_regions/runs"
# 화면(jipge-frontend RegionPage, PolicyPage)이 보내는 모양과 같다
REGION_INPUT = {
    "workAddress": "강남역",
    "maxCommuteMinutes": 40,
    "maxDepositKrw": 10_000_000,
    "maxMonthlyRentKrw": 600_000,
    "rentTypes": ["JEONSE", "MONTHLY"],
    "buildingTypes": ["OFFICETEL"],
    "areaBands": ["A20_40"],
    "priorities": ["COMMUTE", "COST", "PARK", "SAFETY"],
}
POLICY_INPUT = {
    "person": {"birthDate": "1998-05-01", "livesWithParents": False, "maritalStatus": None},
    "income": {"householdMonthlyKrw": 1_234_567},
    "asset": {"generalKrw": 7_654_321, "carValueKrw": None, "ownsHome": False},
    "lease": {"depositKrw": 5_000_000, "monthlyRentKrw": 480_000},
}
BODY = {"clientRunId": "r_1", "input": REGION_INPUT}
SUBJECT = {"type": "MEMBER", "id": "1"}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """실행 이벤트와 Spring 호출을 모은다."""
    calls: dict[str, list[Any]] = {
        "events": [],
        "accept": [],
        "complete": [],
        "reports": [],
        "errors": [],
    }
    calls["tool_inputs"] = []

    class FakeHousingTool:  # 지역추천은 DB가 필요해 가짜로 바꾼다
        args_schema = get_tool("housing_recommend_regions").args_schema

        async def ainvoke(self, tool_input: dict[str, Any]) -> ToolResult[Any]:
            calls["tool_inputs"].append(tool_input)
            return ToolResult[Any](**load_mock_result("housing_recommend_regions"))

    def fake_get_tool(name: str) -> Any:
        return FakeHousingTool() if name == "housing_recommend_regions" else get_tool(name)

    monkeypatch.setattr(tool_runner, "get_tool", fake_get_tool)

    async def fake_subject(request: Any) -> dict[str, str]:
        return SUBJECT

    async def fake_accept(jwt: str | None, guest_id: str | None) -> dict[str, Any]:
        calls["accept"].append(jwt)
        return {"runToken": "run-token", "subject": SUBJECT}

    async def fake_complete(report: dict[str, Any], run_token: str | None = None) -> dict:
        calls["complete"].append((report["subject"], run_token))
        calls["reports"].append(report)
        return {"resultIds": [report["results"][0]["resultId"]]}

    async def fake_start_run(message: str, owner: str) -> tuple[str, str]:
        calls["events"].append("status")
        return "run_test", "run:run_test:events"

    async def fake_publish(key: str, event: str, data: dict[str, Any]) -> None:
        calls["events"].append(event)
        if event == "error":
            calls["errors"].append(data)

    monkeypatch.setattr(runs, "subject_from_request", fake_subject)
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
    async def rejected(jwt: str | None, guest_id: str | None) -> dict[str, Any]:
        raise spring.SpringError(403, "TERMS_REQUIRED", "약관 동의가 필요합니다")

    monkeypatch.setattr(runs.spring, "accept_run", rejected)
    _login(client)

    response = client.post(URL, json=BODY)

    assert response.status_code == 403
    assert response.json()["code"] == "TERMS_REQUIRED"
    assert calls["events"] == []
    assert calls["complete"] == []


def test_guest_run_is_owned_by_guest_from_spring(client, calls, monkeypatch) -> None:
    """실행 주인은 쿠키 값이 아니라 Spring이 확인한 비회원이다."""
    guest = {"type": "GUEST", "id": "g_checked"}
    seen: list[Any] = []

    async def fake_accept(jwt: str | None, guest_id: str | None) -> dict[str, Any]:
        seen.append((jwt, guest_id))
        return {"runToken": "run-token", "subject": guest}

    async def fake_start_run(message: str, owner: str) -> tuple[str, str]:
        seen.append(owner)
        return "run_test", "run:run_test:events"

    monkeypatch.setattr(runs.spring, "accept_run", fake_accept)
    monkeypatch.setattr(runs, "start_run", fake_start_run)
    client.cookies.set(spring.get_spring_settings().guest_cookie_name, "g_cookie")

    assert client.post(URL, json=BODY).status_code == 202
    assert seen == [(None, "g_cookie"), "GUEST:g_checked"]
    assert calls["complete"] == [(guest, "run-token")]


def test_expired_guest_run_is_not_started(client, calls, monkeypatch) -> None:
    async def rejected(jwt: str | None, guest_id: str | None) -> dict[str, Any]:
        raise spring.SpringError(410, "GUEST_EXPIRED", "비회원 이용 시간이 끝났습니다")

    monkeypatch.setattr(runs.spring, "accept_run", rejected)
    response = client.post(URL, json=BODY)

    assert (response.status_code, response.json()["code"]) == (410, "GUEST_EXPIRED")
    assert calls["events"] == []


# ---------------------------------------------------------------------------
# 화면이 보낸 값으로 Tool 실행 (Refs #26)
# ---------------------------------------------------------------------------
def test_region_run_uses_form_values(client, calls) -> None:
    _login(client)

    client.post(URL, json=BODY)

    [tool_input] = calls["tool_inputs"]
    [result] = calls["reports"][0]["results"]
    assert (tool_input["work_address"], tool_input["max_deposit_krw"]) == ("강남역", 10_000_000)
    assert tool_input["rent_types"] == ["JEONSE", "MONTHLY"]
    assert tool_input["priorities"] == ["COMMUTE", "COST", "PARK"]  # Tool은 3개까지 받는다
    assert result["input"]["area_bands"] == ["A20_40"]


def test_policy_run_does_not_save_income(client, calls) -> None:
    """실제 정책 Tool을 돌린다. 저장하는 입력과 결과에 소득·자산 금액이 없다."""
    _login(client)

    client.post(
        URL.replace("recommend_regions", "judge_eligibility"), json={**BODY, "input": POLICY_INPUT}
    )

    assert calls["events"] == ["status", "done"]
    [result] = calls["reports"][0]["results"]
    assert result["output"]["status"] == "NEED_MORE_INFO"
    assert result["input"]["lease"]["monthly_rent_krw"] == 480_000
    assert "1234567" not in str(result) and "7654321" not in str(result)


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"workAddress": None}, "직장 위치"),
        ({"maxCommuteMinutes": 5}, "10분에서 120분"),
    ],
    ids=["빠진-값", "범위-밖"],
)
def test_run_tells_what_to_fix(client, calls, changes, expected) -> None:
    """입력을 고치면 되는 오류는 무엇을 고칠지 알리고, 결과를 저장하지 않는다."""
    _login(client)

    client.post(URL, json={**BODY, "input": {**REGION_INPUT, **changes}})

    [error] = calls["errors"]
    assert (error["code"], error["retryable"]) == ("VALIDATION_FAILED", False)
    assert expected in error["detail"] and "말씀해" not in error["detail"]
    assert (calls["events"], calls["complete"]) == (["status", "error"], [])


@pytest.mark.parametrize(
    "raised, code, retryable",
    [
        (HousingAddressOutOfRangeError(), "HOUSING_ADDRESS_OUT_OF_RANGE", False),
        (HousingDataUnavailableError(), "UPSTREAM_UNAVAILABLE", True),
        (RuntimeError("Tool 장애"), "AI_FAILED", True),
    ],
)
def test_run_error_code(client, calls, monkeypatch, raised, code, retryable) -> None:
    async def broken(*args: Any) -> None:
        raise raised

    monkeypatch.setattr(runs, "run_tool", broken)
    _login(client)

    client.post(URL, json=BODY)

    [error] = calls["errors"]
    assert (error["code"], error["retryable"]) == (code, retryable)
    assert calls["complete"] == []
