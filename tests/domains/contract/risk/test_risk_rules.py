"""등기부 항목 판정·전체 등급 집계 테스트 (설계서 7.2·7.3·7.5절). 모든 값은 합성 데이터다."""

from typing import Any

import pytest

from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    REGISTRY_RULES,
    Counts,
    Evidence,
    Finding,
    aggregate,
    judge_registry,
)

LIST_KEYS = [rule.field_key for rule in REGISTRY_RULES]


def _entry(rank_no: str = "1", holder: str = "○○은행", holder_type: str = "CORPORATION", **extra):
    return {
        "rankNo": rank_no,
        "registeredAt": "2021-03-02",
        "holder": holder,
        "holderType": holder_type,
        **extra,
    }


def _fields(**lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """판정 대상 8개 항목이 모두 '해당 없음'인 추출값. 키워드로 넘긴 항목만 바꾼다."""
    fields = [
        {"key": "issuedDate", "value": "2026-12-15", "source": "PDF_TEXT", "status": "EXTRACTED"},
        {"key": "owners", "value": [], "source": "PDF_TEXT", "status": "EXTRACTED"},
    ]
    for key in LIST_KEYS:
        fields.append(
            {"key": key, "value": lists.get(key, []), "source": "PDF_TEXT", "status": "EXTRACTED"}
        )
    return fields


def _by_code(findings: list[Finding]) -> dict[str, Finding]:
    return {f.code: f for f in findings}


# ---------------------------------------------------------------------------
# 항목 판정
# ---------------------------------------------------------------------------


def test_nothing_registered_is_no_signal():
    findings = judge_registry(_fields())

    assert [f.code for f in findings] == [rule.code for rule in REGISTRY_RULES]  # 판정표 순서
    assert all(f.level == LEVEL_NO_SIGNAL for f in findings)
    assert all(f.reason_code == f"CONTRACT_{f.code}_NONE" for f in findings)
    assert all(f.action_key is None and f.evidence == () for f in findings)
    assert aggregate(findings).overall_level == LEVEL_NO_SIGNAL


@pytest.mark.parametrize(
    ("key", "code"),
    [
        ("auctions", "AUCTION"),
        ("seizures", "SEIZURE"),
        ("provisionalSeizures", "PROVISIONAL_SEIZURE"),
        ("provisionalRegistrations", "PROVISIONAL_REGISTRATION"),
        ("leaseRegistrations", "LEASE_REGISTRATION"),
    ],
)
def test_signal_items(key, code):
    findings = judge_registry(_fields(**{key: [_entry()]}))
    finding = _by_code(findings)[code]

    assert finding.level == LEVEL_SIGNAL
    assert finding.reason_code == f"CONTRACT_{code}_EXISTS"
    assert finding.action_key is not None
    assert aggregate(findings).overall_level == LEVEL_SIGNAL


@pytest.mark.parametrize(
    ("key", "code"),
    [("trusts", "TRUST"), ("mortgages", "MORTGAGE"), ("jeonseRights", "JEONSE_RIGHT")],
)
def test_check_needed_items(key, code):
    findings = judge_registry(_fields(**{key: [_entry(maxClaimKrw=100_000_000)]}))

    assert _by_code(findings)[code].level == LEVEL_CHECK_NEEDED
    assert aggregate(findings).overall_level == LEVEL_CHECK_NEEDED


def test_evidence_and_mortgage_total():
    """보고서 카드 목업과 같은 매물: 신탁 1건, 근저당 1건."""
    findings = _by_code(
        judge_registry(
            _fields(
                trusts=[_entry("3", "○○신탁", registeredAt="2023-06-12")],
                mortgages=[_entry("1", "○○은행", maxClaimKrw=240_000_000)],
            )
        )
    )

    assert findings["TRUST"].evidence == (Evidence("GAPGU", "3", "2023-06-12", "○○신탁"),)
    assert findings["TRUST"].action_key == "CHECK_TRUST_CONSENT"
    assert findings["MORTGAGE"].evidence == (Evidence("EULGU", "1", "2021-03-02", "○○은행"),)
    assert findings["MORTGAGE"].values == {"maxClaimTotalKrw": 240_000_000}
    assert findings["MORTGAGE"].action_key == "CHECK_MORTGAGE_BALANCE"


def test_person_holder_is_masked_in_evidence():
    findings = _by_code(
        judge_registry(_fields(provisionalSeizures=[_entry(holder="홍길동", holder_type="PERSON")]))
    )

    assert findings["PROVISIONAL_SEIZURE"].evidence[0].holder_masked == "홍*동"


def test_mortgage_total_sums_all_mortgages():
    mortgages = [_entry("1", maxClaimKrw=120_000_000), _entry("2", maxClaimKrw=60_000_000)]
    findings = _by_code(judge_registry(_fields(mortgages=mortgages)))

    assert findings["MORTGAGE"].values == {"maxClaimTotalKrw": 180_000_000}
    assert len(findings["MORTGAGE"].evidence) == 2


@pytest.mark.parametrize("amount", [None, "120000000", True])
def test_mortgage_total_unknown_if_any_amount_missing(amount):
    """금액을 모르는 근저당이 있으면 합계를 만들지 않는다. 비율 계산에서 확인 불가로 처리한다."""
    mortgages = [_entry("1", maxClaimKrw=120_000_000), _entry("2", maxClaimKrw=amount)]
    findings = _by_code(judge_registry(_fields(mortgages=mortgages)))

    assert findings["MORTGAGE"].level == LEVEL_CHECK_NEEDED
    assert findings["MORTGAGE"].values == {"maxClaimTotalKrw": None}


@pytest.mark.parametrize(("status", "total"), [("EXTRACTED", None), ("EDITED", 1000)])
def test_mortgage_total_is_unknown_when_eulgu_is_incomplete(status, total):
    """을구를 다 못 읽었으면 놓친 근저당이 있을 수 있다. 사용자가 고친 목록은 믿는다."""
    fields = _fields(mortgages=[_entry(maxClaimKrw=1000)])
    for item in fields:
        if item["key"] == "mortgages":
            item["status"] = status
        if item["key"] == "jeonseRights":
            item |= {"value": None, "status": "EMPTY"}

    mortgage = _by_code(judge_registry(fields))["MORTGAGE"]

    assert mortgage.level == LEVEL_CHECK_NEEDED
    assert mortgage.values == {"maxClaimTotalKrw": total}


def test_user_edited_empty_list_is_no_signal():
    """사용자가 고쳐서 빈 목록이 된 항목(EDITED)도 해당 없음이다."""
    fields = _fields()
    for f in fields:
        if f["key"] == "auctions":
            f.update(source="USER", status="EDITED")

    assert _by_code(judge_registry(fields))["AUCTION"].level == LEVEL_NO_SIGNAL


# ---------------------------------------------------------------------------
# 확인 불가
# ---------------------------------------------------------------------------


def test_unreadable_item_is_unknown_not_no_signal():
    """읽지 못한 항목(EMPTY)은 해당 없음으로 보지 않는다."""
    fields = _fields()
    for f in fields:
        if f["key"] == "seizures":
            f.update(value=None, status="EMPTY")

    finding = _by_code(judge_registry(fields))["SEIZURE"]

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_SEIZURE_UNREADABLE"
    assert finding.action_key is None


def test_missing_field_is_unknown():
    fields = [f for f in _fields() if f["key"] != "trusts"]

    assert _by_code(judge_registry(fields))["TRUST"].level == LEVEL_UNKNOWN


def test_non_list_value_is_unknown():
    fields = _fields()
    for f in fields:
        if f["key"] == "mortgages":
            f["value"] = "근저당 1건"

    assert _by_code(judge_registry(fields))["MORTGAGE"].level == LEVEL_UNKNOWN


@pytest.mark.parametrize("bad_entry", ["압류 1건", None, 3])
def test_malformed_entry_is_unknown(bad_entry):
    """등기 한 건의 모양이 아닌 값이 섞여 있으면 걸러 내지 않고 확인 불가로 본다."""
    fields = _fields(seizures=[bad_entry])

    assert _by_code(judge_registry(fields))["SEIZURE"].level == LEVEL_UNKNOWN


# ---------------------------------------------------------------------------
# 전체 등급 집계 (설계서 7.3·7.5절)
# ---------------------------------------------------------------------------


def test_auction_and_mortgage_is_signal():
    findings = judge_registry(
        _fields(auctions=[_entry()], mortgages=[_entry(maxClaimKrw=100_000_000)])
    )

    assert aggregate(findings).overall_level == LEVEL_SIGNAL
    assert aggregate(findings).counts == Counts(signal=1, check_needed=1, unknown=0)


def test_trust_only_is_check_needed():
    findings = judge_registry(_fields(trusts=[_entry()]))

    assert aggregate(findings).overall_level == LEVEL_CHECK_NEEDED


def test_sale_price_unavailable_only_is_no_signal_with_unknown():
    """시세 없음 + 다른 항목 없음 → 전체 NO_SIGNAL, unknown 1 (설계서 7.5절)."""
    deposit_ratio = Finding("DEPOSIT_RATIO", LEVEL_UNKNOWN, "CONTRACT_SALE_PRICE_UNAVAILABLE")
    summary = aggregate([*judge_registry(_fields()), deposit_ratio])

    assert summary.overall_level == LEVEL_NO_SIGNAL
    assert summary.counts == Counts(signal=0, check_needed=0, unknown=1)


def test_unknown_does_not_lower_check_needed():
    """확인 불가가 섞여도 다른 항목 등급은 그대로다."""
    fields = _fields(trusts=[_entry()])
    for f in fields:
        if f["key"] == "auctions":
            f.update(value=None, status="EMPTY")

    summary = aggregate(judge_registry(fields))

    assert summary.overall_level == LEVEL_CHECK_NEEDED
    assert summary.counts == Counts(signal=0, check_needed=1, unknown=1)


def test_all_unknown_counts_every_item():
    """등기부를 하나도 읽지 못했으면 "위험 신호 없음"이 아니라 확인 필요다."""
    fields = [f for f in _fields() if f["key"] not in LIST_KEYS]
    summary = aggregate(judge_registry(fields))

    assert summary.overall_level == LEVEL_CHECK_NEEDED
    assert summary.registry_unread
    assert summary.counts == Counts(signal=0, check_needed=0, unknown=len(REGISTRY_RULES))


@pytest.mark.parametrize("key", LIST_KEYS)
def test_any_unread_registry_item_is_not_no_signal(key):
    fields = _fields()
    next(f for f in fields if f["key"] == key).update(value=None, status="EMPTY")

    assert aggregate(judge_registry(fields)).overall_level == LEVEL_CHECK_NEEDED


def test_unread_item_does_not_hide_signal():
    fields = _fields(seizures=[_entry()])
    next(f for f in fields if f["key"] == "mortgages").update(value=None, status="EMPTY")

    assert aggregate(judge_registry(fields)).overall_level == LEVEL_SIGNAL
