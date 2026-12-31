"""위험분석 마스킹 테스트 (설계서 11.2절)."""

import pytest

from app.domains.contract.risk.masking import (
    _mask_person_name,
    mask_address_for_card,
    mask_address_for_summary,
    mask_holder,
    strip_unit,
)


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


# ---------------------------------------------------------------------------
# 주소 (ai #65). 주소는 모두 합성 값이다
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dong", "ho", "expected"),
    [
        ("101동", "1203", "서울특별시 마포구 월드컵로 999, 101동 ****호"),
        ("101", "1203호", "서울특별시 마포구 월드컵로 999, 101동 ****호"),
        ("A", "1203", "서울특별시 마포구 월드컵로 999, A동 ****호"),
        # 입력한 글자를 그대로 보여 준다(비교용 정규화를 하지 않는다)
        ("주건축물제1동", "1203", "서울특별시 마포구 월드컵로 999, 주건축물제1동 ****호"),
        (None, "201", "서울특별시 마포구 월드컵로 999, ****호"),
        (None, None, "서울특별시 마포구 월드컵로 999"),
        ("  ", " ", "서울특별시 마포구 월드컵로 999"),
    ],
)
def test_mask_address_for_card_hides_ho(dong, ho, expected):
    """카드 주소는 동까지 남기고 호수만 가린다. 호수 숫자는 어디에도 남지 않는다."""
    masked = mask_address_for_card("서울특별시 마포구 월드컵로 999", dong, ho)

    assert masked == expected
    assert "1203" not in masked and "201" not in masked


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("서울특별시 마포구 월드컵로 999", "마포구 월드컵로"),
        ("서울특별시 마포구 월드컵로12길 999 (서교동)", "마포구 월드컵로12길"),
        ("서울특별시 마포구 서교동 9999-1", "마포구 서교동"),
        ("경기도 수원시 영통구 가상로 999", "영통구 가상로"),
        ("경기도 가상군 가상면 가상리 12", "가상군 가상면"),
    ],
)
def test_mask_address_for_summary_keeps_sigungu_and_road(address, expected):
    """시군구와 도로명(지번 주소면 법정동)만 남긴다. 건물번호·지번은 넣지 않는다."""
    assert mask_address_for_summary(address) == expected


@pytest.mark.parametrize(
    "address",
    [
        None,
        "",
        "세종특별자치시 가상로 999",  # 시군구가 없는 곳
        "서울특별시 마포구",  # 시군구 다음 지명이 없음
        "서울특별시 마포구 999",  # 시군구 다음이 지명이 아님
    ],
)
def test_mask_address_for_summary_is_empty_when_unreadable(address):
    """시군구와 그다음 지명을 찾지 못하면 빈 값이다. 그때 문장에서 주소를 뺀다."""
    assert mask_address_for_summary(address) == ""


@pytest.mark.parametrize(
    ("address", "dong", "ho", "expected"),
    [
        ("월드컵로 999 ○○아파트 101동 1203호", "101", "1203", "월드컵로 999 ○○아파트"),
        ("월드컵로 999, 101동 제1203호", "101동", "1203호", "월드컵로 999"),
        ("월드컵로 999 ○○빌라 203호", None, "203", "월드컵로 999 ○○빌라"),
        ("월드컵로 999 101동1203호", "101", "1203", "월드컵로 999"),
        # 화면이 "101동"에 동을 한 번 더 붙인 경우
        ("월드컵로 999 101동동 1203호호", "101동", "1203호", "월드컵로 999"),
        ("월드컵로 999 ○○아파트", "101", "1203", "월드컵로 999 ○○아파트"),
        # 호수 3이 1203호의 뒷자리를 지우지 않는다
        ("월드컵로 999 1203호", None, "3", "월드컵로 999 1203호"),
        ("월드컵로 999", None, None, "월드컵로 999"),
    ],
)
def test_strip_unit(address, dong, ho, expected):
    assert strip_unit(address, dong, ho) == expected


@pytest.mark.parametrize("ho", ["1203호", "제1203호", "지하101호", "B101호", "1203 호", "나호"])
def test_ho_inside_address_is_hidden_on_card(ho):
    """호수를 따로 입력하지 않고 주소에 적은 경우에도 가린다."""
    assert mask_address_for_card(f"월드컵로 999 {ho}", None, None) == "월드컵로 999 ****호"


def test_ho_right_after_dong_is_hidden():
    assert mask_address_for_card("월드컵로 999 101동1203호", None, None) == (
        "월드컵로 999 101동****호"
    )


def test_hidden_ho_is_shown_once():
    masked = mask_address_for_card("월드컵로 999 203호 (서교동)", None, "203")
    assert masked == "월드컵로 999 ****호 (서교동)"


def test_building_name_with_ho_is_kept():
    assert mask_address_for_card("월드컵로 999 3호관", None, None) == "월드컵로 999 3호관"
