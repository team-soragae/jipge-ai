"""M1 위험분석 목업 OCR 추출값 형식 확인."""

from datetime import UTC, datetime

from app.domains.contract.mocks import load_registry_extract


def test_registry_extract_shape() -> None:
    doc = load_registry_extract()

    assert doc["documentId"].startswith("doc_")
    assert doc["status"] == "REVIEW"
    assert {"issuedDate", "address", "ownerMasked", "entries"} <= set(doc["extracted"])


def test_expires_at_is_in_future() -> None:
    """고정 시각이면 날짜가 지난 뒤 화면이 만료로 처리한다. 항상 미래여야 한다."""
    expires_at = datetime.fromisoformat(load_registry_extract()["expiresAt"])

    assert expires_at > datetime.now(UTC)


def test_entries_follow_card_evidence_format() -> None:
    """항목 형식은 RiskReportCard evidence(section·rankNo·registeredAt·holderMasked)와 같다."""
    for entry in load_registry_extract()["extracted"]["entries"]:
        assert entry["section"] in {"GAPGU", "EULGU"}
        assert isinstance(entry["rankNo"], str)  # "1-1" 같은 부기등기 번호가 있어 문자열
        assert {"purpose", "registeredAt", "holderMasked"} <= set(entry)


def test_person_names_are_masked() -> None:
    extracted = load_registry_extract()["extracted"]
    holders = [extracted["ownerMasked"]] + [e["holderMasked"] for e in extracted["entries"]]

    assert all("*" in h or "○○" in h for h in holders)


def test_loader_returns_fresh_copy() -> None:
    load_registry_extract()["extracted"]["issuedDate"] = "2000-01-01"

    assert load_registry_extract()["extracted"]["issuedDate"] == "2026-12-15"
