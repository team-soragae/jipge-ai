"""동/호 입력값 정규화 테스트."""

import pytest

from app.domains.contract.building.address_normalizer import normalize_dong, normalize_ho


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("101동", "101"),
        ("제101동", "101"),
        (" 101 동 ", "101"),
        ("a동", "A"),
        (None, ""),
    ],
)
def test_normalize_dong_removes_spaces_prefix_and_suffix(text, expected):
    assert normalize_dong(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1203호", "1203"),
        ("제1203호", "1203"),
        ("지하1호", "B1"),
        ("지1호", "B1"),
        ("b01호", "B01"),
        ("", ""),
    ],
)
def test_normalize_ho_unifies_basement_and_suffix(text, expected):
    assert normalize_ho(text) == expected
