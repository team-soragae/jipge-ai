"""위험분석 마스킹 테스트 (설계서 11.2절)."""

import pytest

from app.domains.contract.risk.masking import _mask_person_name, mask_holder


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("홍길동", "홍*동"),
        ("김철", "김*"),
        ("남궁민수", "남**수"),
        ("김", "*"),
        ("", ""),
        (" 홍길동 ", "홍*동"),
    ],
)
def test_mask_person_name(name, expected):
    assert _mask_person_name(name) == expected


def test_corporation_is_not_masked():
    assert mask_holder("○○은행", "CORPORATION") == "○○은행"


@pytest.mark.parametrize("holder_type", ["PERSON", None, "UNKNOWN"])
def test_person_or_unknown_type_is_masked(holder_type):
    """holderType을 알 수 없으면 개인으로 보고 가린다."""
    assert mask_holder("홍길동", holder_type) == "홍*동"


def test_missing_holder_is_empty():
    assert mask_holder(None, "PERSON") == ""
