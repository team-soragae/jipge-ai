"""등기부 추출값 확인·수정과 분석 전 검사. (ai #63) 모든 값은 합성 데이터다."""

import json
from typing import Any, get_args

import pytest

from app.clients.spring import SpringError
from app.domains.contract.document import crypto, service
from app.domains.contract.document.fields import (
    LIST_KEYS,
    SCALAR_KEYS,
    apply_updates,
    missing_required,
)
from app.domains.contract.schemas import FieldUpdate

CODES = {"admCd": "1144012700", "mtYn": "0", "bun": "0999", "ji": "0000"}


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, valkey) -> list[str]:
    """실행 이벤트·Spring 저장을 가짜로 바꾸고, 시작한 작업과 보낸 이벤트 이름을 모은다."""
    sent: list[str] = []

    async def fake_start_run(message: str, owner: str) -> tuple[str, str]:
        sent.append("start")
        return "run_test", "run:run_test:events"

    async def fake_publish_event(key: str, event: str, data: dict[str, Any]) -> None:
        sent.append(event)

    async def fake_accept_run(jwt: str | None) -> dict[str, Any]:
        sent.append("accept")
        return {"runToken": "run-token", "subject": {"type": "MEMBER", "id": "1"}}

    async def fake_complete_run(report: dict[str, Any], run_token: str) -> dict[str, Any]:
        sent.append("spring")
        return {"resultIds": [report["results"][0]["resultId"]]}

    monkeypatch.setattr(service, "start_run", fake_start_run)
    monkeypatch.setattr(service, "publish_event", fake_publish_event)
    monkeypatch.setattr(service.spring, "accept_run", fake_accept_run)
    monkeypatch.setattr(service.spring, "complete_run", fake_complete_run)
    return sent


@pytest.fixture
def url(client, login, events) -> str:
    """회원 1이 등기부를 올려 확인 단계(REVIEW)가 된 문서의 주소."""
    login(client, "1")
    response = client.post(
        "/ai/v1/documents",
        files={"file": ("registry.pdf", b"%PDF-1.7\nsynthetic", "application/pdf")},
        data={"address": "서울 마포구 월드컵로 999", "deposit": "300000000", **CODES},
    )
    events.clear()
    return f"/ai/v1/documents/{response.json()['documentId']}"


def _put(client, url: str, *fields: dict[str, Any]):
    return client.put(f"{url}/fields", json={"fields": list(fields)})


def _field(client, url: str, key: str) -> dict[str, Any]:
    return next(f for f in client.get(url).json()["fields"] if f["key"] == key)


def _set_status(valkey, status: str) -> None:
    (key,) = valkey.data
    document = json.loads(crypto.decrypt(valkey.data[key]))
    document["status"] = status
    valkey.data[key] = crypto.encrypt(json.dumps(document))


# ---------------------------------------------------------------------------
# 확인·수정
# ---------------------------------------------------------------------------


def test_edited_value_is_marked_as_user(client, url):
    before = client.get(url).json()["fields"]

    response = _put(client, url, {"key": "address", "value": " 서울 마포구 합성로 1 "})

    assert response.status_code == 200
    assert response.json() == {"missingRequired": [], "issuedDateWarning": False}
    assert _field(client, url, "address") == {
        "key": "address",
        "value": "서울 마포구 합성로 1",
        "source": "USER",
        "status": "EDITED",
    }
    after = client.get(url).json()["fields"]
    assert [f for f in after if f["key"] != "address"] == [
        f for f in before if f["key"] != "address"
    ]


def test_sending_everything_back_changes_nothing(client, url):
    """화면이 받은 값을 그대로 보내도 고친 것으로 표시하지 않는다."""
    before = client.get(url).json()["fields"]

    assert _put(client, url, *before).status_code == 200

    assert client.get(url).json()["fields"] == before


def test_entries_can_be_added(client, url):
    entry = {"rankNo": "2", "registeredAt": "2026-01-02", "holder": "△△은행", "maxClaimKrw": 1000}

    assert _put(client, url, {"key": "mortgages", "value": [entry]}).status_code == 200

    saved = _field(client, url, "mortgages")
    assert saved["status"] == "EDITED"
    assert {k: v for k, v in saved["value"][0].items() if v is not None} == entry


def test_empty_list_means_none_and_null_means_unread(client, url):
    """빈 목록은 "해당 없음", null은 "읽지 못함"이다(설계서 4.2절)."""
    _put(client, url, {"key": "trusts", "value": []}, {"key": "mortgages", "value": None})

    assert _field(client, url, "trusts")["status"] == "EDITED"
    assert _field(client, url, "mortgages")["status"] == "EMPTY"


def test_blank_rows_are_not_saved_as_entries(client, url):
    """줄만 추가하고 비워 두면 등기로 세지 않는다. 빈 줄만 있으면 "읽지 못함"이다."""
    blank = {"rankNo": "", "holder": " ", "holderType": "PERSON"}

    _put(
        client,
        url,
        {"key": "seizures", "value": [blank]},
        {"key": "trusts", "value": [{"holder": "○○신탁"}, blank]},
    )

    seizures, trusts = _field(client, url, "seizures"), _field(client, url, "trusts")
    assert (seizures["value"], seizures["status"]) == (None, "EMPTY")
    assert [e["holder"] for e in trusts["value"]] == ["○○신탁"]


@pytest.mark.parametrize(
    ("key", "value"),
    [("issuedDate", ""), ("address", "  "), ("owners", []), ("owners", [{"holder": ""}])],
)
def test_clearing_required_field_is_reported(client, url, key, value):
    response = _put(client, url, {"key": key, "value": value})

    assert response.status_code == 200
    assert response.json()["missingRequired"] == [key]


def test_old_issued_date_warns(client, url):
    response = _put(client, url, {"key": "issuedDate", "value": "2020-01-01"})

    assert response.json() == {"missingRequired": [], "issuedDateWarning": True}


@pytest.mark.parametrize(
    "field",
    [
        {"key": "ocrText", "value": "판독 원문"},
        {"key": "address"},
        {"key": "address", "value": "가" * 201},
        {"key": "issuedDate", "value": "2026-13-01"},
        {"key": "exclusiveArea", "value": -1},
        {"key": "owners", "value": "김합성"},
        {"key": "mortgages", "value": [{"maxClaimKrw": -1}]},
        {"key": "mortgages", "value": [{"maxClaimKrw": "2억"}]},
    ],
)
def test_wrong_value_is_422_and_not_saved(client, url, field):
    before = client.get(url).json()

    assert _put(client, url, field).status_code == 422

    assert client.get(url).json() == before


def test_only_owner_can_edit(client, url, login):
    login(client, "2")

    assert _put(client, url, {"key": "address", "value": "합성"}).status_code == 404


def test_edit_requires_login(client, valkey):
    response = _put(client, "/ai/v1/documents/doc_any", {"key": "address", "value": "합성"})

    assert response.status_code == 401


@pytest.mark.parametrize("status", ["EXTRACTING", "ANALYZING", "ANALYZED", "CANCELLED"])
def test_edit_and_analyze_only_in_review(client, url, valkey, events, status):
    _set_status(valkey, status)

    edited = _put(client, url, {"key": "address", "value": "합성"})
    analyzed = client.post(f"{url}/analyze", json={})

    for response in (edited, analyzed):
        assert response.status_code == 409
        assert response.json()["code"] == "DOCUMENT_NOT_EDITABLE"
    assert events == []


def test_edit_after_expiry_is_410(client, url, monkeypatch, valkey):
    """읽고 저장하는 사이에 만료되면 저장된 척하지 않는다."""

    async def expired_set(key: str, value: str, **options: Any) -> None:
        return None  # 키가 없으면 저장하지 않는다(xx)

    monkeypatch.setattr(valkey, "set", expired_set)

    assert _put(client, url, {"key": "address", "value": "합성"}).status_code == 410


# ---------------------------------------------------------------------------
# 분석 전 검사
# ---------------------------------------------------------------------------


def test_analyze_without_required_fields_is_422(client, url, events):
    _put(client, url, {"key": "issuedDate", "value": None}, {"key": "owners", "value": []})

    response = client.post(f"{url}/analyze", json={})

    assert response.status_code == 422
    assert response.json()["code"] == "REQUIRED_FIELDS_MISSING"
    assert response.json()["detail"] == {"missingRequired": ["issuedDate", "owners"]}
    assert events == []  # 작업을 만들지 않는다


def test_analyze_works_after_filling_required_fields(client, url, events):
    _put(client, url, {"key": "issuedDate", "value": None})
    _put(client, url, {"key": "issuedDate", "value": "2020-01-01"})

    # 발급일이 1개월을 넘어도 경고만 하고 분석은 된다(D-20)
    assert client.post(f"{url}/analyze", json={}).status_code == 202
    assert events == ["accept", "start", "spring", "done"]


def test_analyze_checks_document_and_owner(client, url, events, login):
    assert client.post("/ai/v1/documents/doc_any/analyze", json={}).status_code == 404
    login(client, "2")

    assert client.post(f"{url}/analyze", json={}).status_code == 404
    assert events == []


def test_analyze_returns_run_token_to_spring(client, url, monkeypatch):
    """접수할 때 받은 subject와 실행 토큰을 저장할 때 그대로 돌려준다(ai #136)."""
    accepted = {"runToken": "token-from-spring", "subject": {"type": "MEMBER", "id": "from-spring"}}
    seen: dict[str, Any] = {}

    async def accept_run(jwt: str | None) -> dict[str, Any]:
        seen["jwt"] = jwt
        return accepted

    async def complete_run(report: dict[str, Any], run_token: str) -> dict[str, Any]:
        seen.update(subject=report["subject"], run_token=run_token)
        return {"resultIds": [report["results"][0]["resultId"]]}

    monkeypatch.setattr(service.spring, "accept_run", accept_run)
    monkeypatch.setattr(service.spring, "complete_run", complete_run)

    assert client.post(f"{url}/analyze", json={}).status_code == 202

    assert seen["jwt"]  # 로그인 쿠키의 JWT를 넘긴다
    assert seen["subject"] == accepted["subject"]
    assert seen["run_token"] == accepted["runToken"]


def test_analyze_sends_confirmed_values(client, url, monkeypatch):
    """목업이 아니라 사용자가 확인한 값으로 분석해 저장한다."""
    sent: list[dict[str, Any]] = []

    async def complete_run(report: dict[str, Any], run_token: str) -> dict[str, Any]:
        sent.append(report)
        return {"resultIds": [report["results"][0]["resultId"]]}

    monkeypatch.setattr(service.spring, "complete_run", complete_run)
    seizure = {"rankNo": "4", "registeredAt": "2026-01-02", "holder": "홍길동"}
    _put(client, url, {"key": "seizures", "value": [{**seizure, "holderType": "PERSON"}]})

    client.post(f"{url}/analyze", json={})

    (report,) = sent
    levels = {f["code"]: f["level"] for f in report["results"][0]["output"]["data"]["findings"]}
    assert levels["SEIZURE"] == "SIGNAL"
    assert report["riskAnalysis"]["resultId"] == report["results"][0]["resultId"]
    assert report["riskAnalysis"]["confirmedData"]["editedKeys"] == ["seizures"]
    assert "홍길동" not in json.dumps(report, ensure_ascii=False)


@pytest.fixture
def reports(monkeypatch: pytest.MonkeyPatch, url) -> list[dict[str, Any]]:
    """Spring에 보낸 실행 완료 보고를 모은다."""
    sent: list[dict[str, Any]] = []

    async def complete_run(report: dict[str, Any], run_token: str) -> dict[str, Any]:
        sent.append(report)
        return {"resultIds": [report["results"][0]["resultId"]]}

    monkeypatch.setattr(service.spring, "complete_run", complete_run)
    return sent


def test_analyze_from_chat_sends_result_card(client, url, reports):
    """대화에서 누르면 입력 카드 ID와, 저장할 결과를 가리키는 카드를 함께 보낸다(설계서 9.4절)."""
    body = {"conversationId": "conv_1", "inputComponentId": "cmp_input"}

    client.post(f"{url}/analyze", json=body)

    (report,) = reports
    assert report["conversationId"] == "conv_1"
    assert report["inputComponentId"] == "cmp_input"
    (card,) = report["components"]
    # Spring CardPayload의 필드와 길이 제한
    assert set(card) == {
        "componentId",
        "resultId",
        "type",
        "schemaVersion",
        "props",
        "fallbackText",
    }
    assert card["type"] == "RiskReportCard"
    assert card["resultId"] == report["results"][0]["resultId"]
    assert card["componentId"].startswith("cmp_") and len(card["componentId"]) == 30
    assert 0 < len(card["fallbackText"]) <= 500
    assert len(json.dumps(card["props"], ensure_ascii=False).encode()) < 64 * 1024
    assert card["props"]["overallLevel"] == report["riskAnalysis"]["overallLevel"]


def test_analyze_from_tab_sends_no_card(client, url, reports):
    """위험분석 탭에서 누르면 붙일 메시지가 없다. 결과는 이력에만 남는다."""
    client.post(f"{url}/analyze", json={})

    (report,) = reports
    assert "components" not in report
    assert "inputComponentId" not in report


def test_too_long_input_component_id_is_422_before_analysis(client, url, events):
    response = client.post(f"{url}/analyze", json={"inputComponentId": "c" * 31})

    assert response.status_code == 422
    assert events == []


def test_values_are_removed_after_analysis(client, url, valkey):
    client.post(f"{url}/analyze", json={})

    document = client.get(url).json()
    assert (document["status"], document["fields"]) == ("ANALYZED", [])
    (saved,) = valkey.data.values()
    assert json.loads(crypto.decrypt(saved))["input"] == {}


def test_failed_analysis_removes_values_and_hides_them_from_log(
    client, url, events, monkeypatch, caplog
):
    async def broken(document: dict[str, Any]) -> None:
        raise ValueError("홍길동 서울 마포구")

    async def fake_publish_run_error(key: str, exc: Exception) -> None:
        events.append("error")

    monkeypatch.setattr(service.analysis, "analyze", broken)
    monkeypatch.setattr(service, "publish_run_error", fake_publish_run_error)

    client.post(f"{url}/analyze", json={})

    document = client.get(url).json()
    assert (document["status"], document["fields"]) == ("FAILED", [])
    assert document["failureCode"] == "RISK_ANALYSIS_FAILED"
    assert events == ["accept", "start", "error"]
    assert "홍길동" not in caplog.text


def test_registry_events_belong_to_uploader(client, login, events, monkeypatch):
    """업로드와 분석 진행 이벤트는 등기부를 올린 회원만 볼 수 있다(ai #137)."""
    owners: list[str] = []

    async def record_owner(message: str, owner: str) -> tuple[str, str]:
        owners.append(owner)
        return "run_test", "run:run_test:events"

    monkeypatch.setattr(service, "start_run", record_owner)
    login(client, "7")
    uploaded = client.post(
        "/ai/v1/documents",
        files={"file": ("registry.pdf", b"%PDF-1.7\nsynthetic", "application/pdf")},
        data={"address": "서울 마포구 월드컵로 999", "deposit": "300000000", **CODES},
    )
    client.post(f"/ai/v1/documents/{uploaded.json()['documentId']}/analyze", json={})

    assert owners == ["MEMBER:7", "MEMBER:7"]


def test_second_click_is_409(client, url, valkey, events, monkeypatch):
    """접수하는 사이 다른 요청이 먼저 분석을 시작했으면 두 번 분석하지 않는다."""

    async def slow_accept(jwt: str | None) -> dict[str, Any]:
        _set_status(valkey, "ANALYZING")
        return {"runToken": "run-token", "subject": {"type": "MEMBER", "id": "1"}}

    monkeypatch.setattr(service.spring, "accept_run", slow_accept)

    assert client.post(f"{url}/analyze", json={}).status_code == 409
    assert events == []


def test_document_can_be_analyzed_again_when_run_is_not_created(client, url, monkeypatch):
    async def broken_start(message: str, owner: str) -> tuple[str, str]:
        raise SpringError(503, "ANY", "작업을 만들지 못함")

    with monkeypatch.context() as patch:
        patch.setattr(service, "start_run", broken_start)
        assert client.post(f"{url}/analyze", json={}).status_code == 503

    assert client.get(url).json()["status"] == "REVIEW"
    assert client.post(f"{url}/analyze", json={}).status_code == 202


@pytest.mark.parametrize("value", ["2026.12.15", "20261215", "2026-W51-2", "2026-13-40", "어제"])
def test_unreadable_issued_date_counts_as_missing(value):
    """날짜로 읽을 수 없는 발급일은 Spring이 저장하지 못한다. 분석 전에 다시 입력받는다."""
    fields = [
        {"key": "issuedDate", "value": value},
        {"key": "address", "value": "합성 주소"},
        {"key": "owners", "value": [{"holder": "홍길동"}]},
    ]
    assert missing_required(fields) == ["issuedDate"]


def test_analyze_stops_when_spring_refuses(client, url, events, monkeypatch):
    """약관 동의 전 등으로 접수가 거절되면 그 오류를 그대로 주고 작업을 만들지 않는다."""

    async def refuse(jwt: str | None) -> dict[str, Any]:
        raise SpringError(403, "TERMS_NOT_AGREED", "약관에 동의해 주세요")

    monkeypatch.setattr(service.spring, "accept_run", refuse)

    response = client.post(f"{url}/analyze", json={})

    assert response.status_code == 403
    assert response.json()["code"] == "TERMS_NOT_AGREED"
    assert events == []


# ---------------------------------------------------------------------------
# 부품
# ---------------------------------------------------------------------------


def test_update_models_cover_every_key():
    """추출 항목이 늘었는데 수정 요청 형식을 빠뜨리면 실패한다."""
    models = get_args(get_args(FieldUpdate)[0])
    keys = [key for m in models for key in get_args(m.model_fields["key"].annotation)]

    assert sorted(keys) == sorted((*SCALAR_KEYS, *LIST_KEYS))


def test_apply_updates_adds_missing_item_and_keeps_input():
    fields = [{"key": "address", "value": None, "source": "OCR", "status": "EMPTY"}]

    result = apply_updates(fields, {"address": None, "issuedDate": "2026-12-01"})

    assert result[0] == fields[0]
    assert result[1]["status"] == "EDITED"
    assert len(fields) == 1
    assert missing_required(result) == ["address", "owners"]
