"""등기부 API 흐름 테스트: 업로드 → 조회 → 확인·수정 → 분석 진행 / 취소.

Valkey는 메모리 저장소(conftest), 실행 이벤트와 Spring 저장은 가짜 함수로 바꾼다.
모든 값은 합성 데이터다.
"""

import json
from typing import Any

import pytest

from app.domains.contract.config import ContractSettings
from app.domains.contract.document import crypto, service, store
from app.domains.contract.document.extract import extract_fields
from app.domains.contract.document.registry_parser import Extraction
from tests.domains.contract.document.fake_registry import MORTGAGE_ROW, build_registry

PDF = b"%PDF-1.7\nsynthetic registry"
FORM = {"address": "서울 마포구 월드컵로 999", "deposit": "300000000"}
CODES = {"admCd": "1144012700", "mtYn": "0", "bun": "0999", "ji": "0000"}
EDITED_ISSUED_DATE = {
    "key": "issuedDate",
    "value": "2026-12-20",
    "source": "USER",
    "status": "EDITED",
}


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, valkey) -> list[tuple[str, dict[str, Any]]]:
    """실행 이벤트·Spring 저장을 가짜로 바꾸고, 보낸 이벤트를 모은다."""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_start_run(message: str, owner: str) -> tuple[str, str]:
        return "run_test", "run:run_test:events"

    async def fake_publish_event(key: str, event: str, data: dict[str, Any]) -> None:
        sent.append((event, data))

    async def fake_publish_run_error(key: str, exc: Exception) -> None:
        sent.append(("error", {}))

    async def fake_accept_run(jwt: str | None) -> dict[str, Any]:
        return {"runToken": "run-token", "subject": {"type": "MEMBER", "id": "1"}}

    async def fake_complete_run(report: dict[str, Any], run_token: str) -> dict[str, Any]:
        sent.append(("spring", report))
        return {"resultIds": [report["results"][0]["resultId"]]}

    monkeypatch.setattr(service, "start_run", fake_start_run)
    monkeypatch.setattr(service, "publish_event", fake_publish_event)
    monkeypatch.setattr(service, "publish_run_error", fake_publish_run_error)
    monkeypatch.setattr(service.spring, "accept_run", fake_accept_run)
    monkeypatch.setattr(service.spring, "complete_run", fake_complete_run)
    return sent


@pytest.fixture
def member(client, login):
    """회원 1로 로그인한 클라이언트."""
    login(client, "1")
    return client


def _upload(client, content: bytes = PDF, **form: str):
    return client.post(
        "/ai/v1/documents",
        files={"file": ("registry.pdf", content, "application/pdf")},
        data={**FORM, **CODES, **form},
    )


def _uploaded(client) -> str:
    response = _upload(client)
    assert response.status_code == 202
    return response.json()["documentId"]


# ---------------------------------------------------------------------------
# 업로드
# ---------------------------------------------------------------------------


def test_upload_extracts_and_reviews(member, events):
    response = _upload(member)

    body = response.json()
    assert response.status_code == 202
    assert body["documentId"].startswith("doc_")
    assert body["runId"] == "run_test"
    assert events == [("done", {})]  # 추출이 끝나면 done

    document = member.get(f"/ai/v1/documents/{body['documentId']}").json()
    assert document["status"] == "REVIEW"
    assert {f["key"] for f in document["fields"]} >= {"issuedDate", "address", "owners"}
    assert document["missingRequired"] == []


def test_upload_requires_login(client, events):
    assert _upload(client).status_code == 401
    assert events == []


def test_upload_rejects_unsupported_file(member, events):
    response = _upload(member, content=b"GIF89a")

    assert response.status_code == 415
    assert response.json()["code"] == "UNSUPPORTED_FILE_TYPE"
    assert events == []  # 실행 이벤트를 만들지 않는다


@pytest.mark.parametrize(
    "codes",
    [
        {},  # 주소 코드 없음
        {"admCd": "1144012700"},  # 일부만
        {**CODES, "bun": "999"},  # 형식이 틀림(4자리가 아님)
    ],
)
def test_upload_requires_address_code(member, events, codes):
    """주소 코드 4개는 필수다. 빠지거나 형식이 틀리면 422이고 작업을 만들지 않는다."""
    response = member.post(
        "/ai/v1/documents",
        files={"file": ("registry.pdf", PDF, "application/pdf")},
        data={**FORM, **codes},
    )

    assert response.status_code == 422
    assert events == []


def test_extracted_values_are_trimmed_before_saving(member, events, monkeypatch, valkey):
    """추출 결과의 판독 원문 등은 저장하지 않는다."""

    async def chatty_extract(content: bytes, file_type: str) -> Extraction:
        fields = [
            {"key": "address", "value": "합성 주소", "source": "OCR", "status": "EXTRACTED"},
            {"key": "ocrText", "value": "판독 원문 전체", "source": "OCR", "status": "EXTRACTED"},
        ]
        return Extraction(fields=fields, warnings=["확인해 주세요."])

    monkeypatch.setattr(service, "extract_fields", chatty_extract)

    document_id = _uploaded(member)

    document = member.get(f"/ai/v1/documents/{document_id}").json()
    assert [f["key"] for f in document["fields"]] == ["address"]
    assert document["warnings"] == ["확인해 주세요."]


def test_upload_without_key_is_503(member, events, monkeypatch, valkey):
    """암호화 키가 없으면 평문으로 저장하지 않고 업로드를 거절한다."""
    settings = ContractSettings(_env_file=None, document_key=None)
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)

    response = _upload(member)

    assert response.status_code == 503
    assert valkey.data == {}
    assert events == []


def test_extraction_failure_is_failed(member, events, monkeypatch):
    async def broken_extract(content: bytes, file_type: str) -> Extraction:
        raise RuntimeError("판독 실패")

    monkeypatch.setattr(service, "extract_fields", broken_extract)

    document_id = _uploaded(member)

    document = member.get(f"/ai/v1/documents/{document_id}").json()
    assert document["status"] == "FAILED"
    assert document["failureCode"] == "OCR_FAILED"
    assert document["fields"] == []


@pytest.mark.parametrize(
    ("content", "status", "failure_code"),
    [
        (build_registry(eulgu=[MORTGAGE_ROW], summary=False), "REVIEW", None),
        (build_registry(title="건축물대장"), "FAILED", "NOT_REGISTRY_DOCUMENT"),
        (PDF, "FAILED", "OCR_FAILED"),  # 깨진 PDF
        (b"\xff\xd8\xff synthetic", "FAILED", "OCR_FAILED"),  # 사진. OCR이 아직 없다
    ],
)
def test_real_extraction_result(member, events, monkeypatch, content, status, failure_code):
    monkeypatch.setattr(service, "extract_fields", extract_fields)

    response = _upload(member, content)

    document = member.get(f"/ai/v1/documents/{response.json()['documentId']}").json()
    assert (document["status"], document["failureCode"]) == (status, failure_code)
    assert events[-1] == ("done", {})
    if status == "REVIEW":
        assert document["missingRequired"] == []


# ---------------------------------------------------------------------------
# 조회·취소
# ---------------------------------------------------------------------------


def test_other_member_cannot_read(member, events, login):
    document_id = _uploaded(member)
    login(member, "2")

    assert member.get(f"/ai/v1/documents/{document_id}").status_code == 404


def test_cancel_removes_extracted_values(member, events):
    document_id = _uploaded(member)

    assert member.delete(f"/ai/v1/documents/{document_id}").status_code == 204

    document = member.get(f"/ai/v1/documents/{document_id}").json()
    assert document["status"] == "CANCELLED"
    assert document["fields"] == []
    # 다시 취소해도 그대로 204
    assert member.delete(f"/ai/v1/documents/{document_id}").status_code == 204


def test_cannot_cancel_while_analyzing(member, events, valkey):
    """분석 중에 취소하면 분석 결과와 취소 상태가 엇갈린다. 막는다."""
    document_id = _uploaded(member)
    key = f"contract:document:{document_id}"
    document = json.loads(crypto.decrypt(valkey.data[key]))
    document["status"] = "ANALYZING"
    valkey.data[key] = crypto.encrypt(json.dumps(document))

    assert member.delete(f"/ai/v1/documents/{document_id}").status_code == 409


# ---------------------------------------------------------------------------
# 분석 진행
# ---------------------------------------------------------------------------


def test_analyze_saves_to_spring(member, events):
    """필수 항목이 있으면 분석이 Spring 저장까지 이어진다."""
    document_id = _uploaded(member)

    response = member.post(f"/ai/v1/documents/{document_id}/analyze", json={})

    assert response.status_code == 202
    assert any(event == "spring" for event, _ in events)
    assert events[-1][0] == "done"


def test_analyze_requires_login(client, events):
    assert client.post("/ai/v1/documents/doc_any/analyze", json={}).status_code == 401
    assert events == []


def test_cancel_during_extraction_keeps_cancelled(member, events, monkeypatch, valkey):
    """추출(OCR) 도중 취소하면, 늦게 끝난 추출이 추출값을 다시 저장하지 않는다."""

    async def slow_extract(content: bytes, file_type: str) -> Extraction:
        # 추출하는 사이 사용자가 취소했다고 친다
        (key,) = valkey.data
        document = json.loads(crypto.decrypt(valkey.data[key]))
        await store.close(valkey, document, store.STATUS_CANCELLED)
        field = {"key": "address", "value": "합성 주소", "source": "OCR", "status": "EXTRACTED"}
        return Extraction(fields=[field])

    monkeypatch.setattr(service, "extract_fields", slow_extract)

    document_id = _uploaded(member)

    document = member.get(f"/ai/v1/documents/{document_id}").json()
    assert document["status"] == "CANCELLED"
    assert document["fields"] == []
    assert events[-1] == ("done", {})


def test_storage_error_after_extraction_sends_error(member, events, monkeypatch, valkey):
    """추출 뒤 저장소 오류가 나면 done 대신 error를 보낸다. 화면이 계속 기다리지 않게."""

    async def broken_load(valkey, document_id: str, owner_id: str) -> dict[str, Any]:
        raise ConnectionError("valkey down")

    monkeypatch.setattr(service.store, "load", broken_load)

    _uploaded(member)

    assert events[-1] == ("error", {})
