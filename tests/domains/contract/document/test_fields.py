"""필수 항목, 발급일 경고 테스트. 모든 값은 합성 데이터다."""

from datetime import date

import pytest

from app.domains.contract.document.fields import (
    issued_date_warning,
    keep_known_fields,
    missing_required,
)


def _field(key, value, source="PDF_TEXT", status="EXTRACTED"):
    return {"key": key, "value": value, "source": source, "status": status}


OWNER = {"rankNo": "2", "registeredAt": "2019-05-20", "holder": "김가나", "holderType": "PERSON"}


def _complete_fields():
    return [
        _field("issuedDate", "2026-12-15"),
        _field("address", "서울 마포구 월드컵로 999"),
        _field("owners", [OWNER]),
        _field("mortgages", []),
    ]


# ---------------------------------------------------------------------------
# 필수 항목
# ---------------------------------------------------------------------------


def test_complete_fields_have_no_missing():
    assert missing_required(_complete_fields()) == []


def test_missing_required_items():
    fields = [
        _field("issuedDate", None, "OCR", "EMPTY"),
        _field("address", ""),
        _field("owners", []),  # 소유자는 빈 목록도 비어 있는 것
    ]

    assert missing_required(fields) == ["issuedDate", "address", "owners"]


def test_absent_required_item_is_missing():
    fields = [f for f in _complete_fields() if f["key"] != "owners"]

    assert missing_required(fields) == ["owners"]


# ---------------------------------------------------------------------------
# 발급일 경고 (1개월 초과)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("issued", "today", "expected"),
    [
        ("2026-11-22", date(2026, 12, 22), False),  # 딱 1개월: 경고 없음
        ("2026-11-21", date(2026, 12, 22), True),  # 1개월 + 1일
        ("2026-12-22", date(2026, 12, 22), False),
        ("2026-02-28", date(2026, 3, 31), False),  # 3/31의 1개월 전은 2/28
        ("2026-02-27", date(2026, 3, 31), True),
        ("2025-12-21", date(2026, 1, 22), True),  # 해를 넘김
    ],
)
def test_issued_date_warning(issued, today, expected):
    fields = [_field("issuedDate", issued)]

    assert issued_date_warning(fields, today) is expected


@pytest.mark.parametrize("value", [None, "날짜 아님", 20261215])
def test_issued_date_warning_without_valid_date(value):
    assert issued_date_warning([_field("issuedDate", value)], date(2026, 12, 22)) is False


# ---------------------------------------------------------------------------
# 저장할 값 줄이기 (설계서 11.1절)
# ---------------------------------------------------------------------------


def test_keep_known_fields_drops_unused_values():
    """OCR이 덧붙인 판독 원문·신뢰도, 정해지지 않은 항목은 저장하지 않는다."""
    fields = [
        {
            **_field("address", "서울 마포구 월드컵로 999"),
            "rawText": "판독 원문",
            "confidence": 0.9,
        },
        _field("residentNumber", "주민번호 같은 값"),
        _field("owners", [{**OWNER, "rawText": "원문 한 줄", "share": "1/2"}]),
        "모양이 틀린 값",
    ]

    kept = keep_known_fields(fields)

    assert kept == [_field("address", "서울 마포구 월드컵로 999"), _field("owners", [OWNER])]


def test_keep_known_fields_drops_non_dict_entries():
    """등기 한 건이 딕셔너리가 아니면(판독 원문 등) 버리고, 목록이 아니면 빈 목록으로 둔다."""
    fields = [
        _field("owners", [OWNER, "홍길동 원문 한 줄"]),
        _field("mortgages", "근저당 원문 통째로"),
    ]

    kept = keep_known_fields(fields)

    assert kept == [_field("owners", [OWNER]), _field("mortgages", [])]


def test_keep_known_fields_keeps_unread_list_as_none():
    """읽지 못한 목록 항목(None)은 빈 목록으로 바꾸지 않는다. 화면에는 null로 보인다."""
    fields = [_field("mortgages", None)]

    assert keep_known_fields(fields) == [_field("mortgages", None)]
