"""전월세 원본 정리 테스트. 실제 응답 모양을 본뜬 가짜 XML로 검증한다."""

import csv
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date

import pytest

from app.domains.housing.batch.parse_rent import (
    RentTransaction,
    SkipItem,
    area_band,
    build_dong_index,
    contract_type,
    parse_all,
    parse_item,
    to_int,
    write_csv,
)

DONG_INDEX = {("11440", "합정동"): "1144012200", ("11440", "연남동"): "1144012600"}


def make_item(**tags: str) -> ET.Element:
    item = ET.Element("item")
    for tag, value in tags.items():
        ET.SubElement(item, tag).text = value
    return item


def apt_item(**overrides: str) -> ET.Element:
    tags = {
        "sggCd": "11440",
        "umdNm": "합정동",
        "aptNm": "합정아파트",
        "deposit": "20,000",
        "monthlyRent": "80",
        "excluUseAr": "47.78",
        "contractType": "신규",
        "dealYear": "2026",
        "dealMonth": "11",
        "dealDay": "9",
        "floor": "4",
    }
    tags.update(overrides)
    return make_item(**tags)


def response_xml(items: list[ET.Element]) -> str:
    root = ET.Element("response")
    header = ET.SubElement(root, "header")
    ET.SubElement(header, "resultCode").text = "000"
    body_items = ET.SubElement(ET.SubElement(root, "body"), "items")
    body_items.extend(items)
    return ET.tostring(root, encoding="unicode")


@pytest.mark.parametrize(
    ("text", "expected"), [("20,000", 20000), (" 0 ", 0), ("105", 105), ("1,234,567", 1234567)]
)
def test_to_int(text, expected):
    assert to_int(text) == expected


@pytest.mark.parametrize("text", ["", " ", None, "abc"])
def test_to_int_rejects_non_numbers(text):
    with pytest.raises(ValueError):
        to_int(text)


@pytest.mark.parametrize(
    ("area", "band"),
    [
        (0.1, "UNDER_20"),
        (19.99, "UNDER_20"),
        (20.0, "A20_40"),
        (39.99, "A20_40"),
        (40.0, "A40_60"),
        (59.99, "A40_60"),
        (60.0, "OVER_60"),
        (120.0, "OVER_60"),
    ],
)
def test_area_band_boundaries(area, band):
    assert area_band(area) == band


@pytest.mark.parametrize(
    ("text", "expected"),
    [("신규", "NEW"), ("갱신", "RENEWAL"), (" ", "NEW"), ("", "NEW"), (None, "NEW")],
)
def test_contract_type_treats_blank_as_new(text, expected):
    assert contract_type(text) == expected


def test_parse_item_monthly_apartment():
    row = parse_item(apt_item(), "APT", DONG_INDEX)

    assert row == RentTransaction(
        bjd_code="1144012200",
        gu_code="11440",
        building_type="APT",
        rent_type="MONTHLY",
        contract_type="NEW",
        deposit_manwon=20000,
        monthly_rent_manwon=80,
        area_m2=47.78,
        area_basis="EXCLUSIVE",
        area_band="A40_60",
        deal_date=date(2026, 11, 9),
        building_name="합정아파트",
        floor=4,
    )


def test_parse_item_jeonse_when_monthly_rent_is_zero():
    row = parse_item(apt_item(monthlyRent="0", contractType="갱신"), "APT", DONG_INDEX)

    assert row.rent_type == "JEONSE"
    assert row.contract_type == "RENEWAL"


def test_parse_item_detached_uses_contract_area():
    item = make_item(
        sggCd="11440",
        umdNm="연남동",
        deposit="14,600",
        monthlyRent="0",
        totalFloorAr="26",
        contractType=" ",
        dealYear="2026",
        dealMonth="11",
        dealDay="6",
    )

    row = parse_item(item, "DETACHED", DONG_INDEX)

    assert (row.area_m2, row.area_basis, row.area_band) == (26.0, "CONTRACT", "A20_40")
    assert row.building_name == ""
    assert row.floor is None


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"umdNm": "없는동"}, "법정동 없음"),
        ({"sggCd": "11110"}, "법정동 없음"),
        ({"deposit": " "}, "금액·날짜 오류"),
        ({"dealDay": "32"}, "금액·날짜 오류"),
        ({"excluUseAr": " "}, "면적 없음"),
        ({"excluUseAr": "0"}, "면적 없음"),
    ],
)
def test_parse_item_skips_invalid(overrides, reason):
    with pytest.raises(SkipItem, match=reason):
        parse_item(apt_item(**overrides), "APT", DONG_INDEX)


def test_parse_item_basement_floor():
    assert parse_item(apt_item(floor="-1"), "APT", DONG_INDEX).floor == -1


def test_parse_all_reads_every_type_and_counts_skips(tmp_path):
    (tmp_path / "APT" / "11440").mkdir(parents=True)
    (tmp_path / "APT" / "11440" / "202611_p1.xml").write_text(
        response_xml([apt_item(), apt_item(umdNm="없는동")]), encoding="utf-8"
    )
    (tmp_path / "OFFICETEL" / "11440").mkdir(parents=True)
    (tmp_path / "OFFICETEL" / "11440" / "202611_p1.xml").write_text(
        response_xml([apt_item(aptNm="", offiNm="합정오피스텔", excluUseAr="25")]),
        encoding="utf-8",
    )

    rows, skipped = parse_all(tmp_path, DONG_INDEX)

    assert [(r.building_type, r.building_name) for r in rows] == [
        ("APT", "합정아파트"),
        ("OFFICETEL", "합정오피스텔"),
    ]
    assert skipped == Counter({"법정동 없음": 1})


def test_build_dong_index(tmp_path):
    path = tmp_path / "bjd.txt"
    lines = [
        "법정동코드\t법정동명\t폐지여부",
        "1144012200\t서울특별시 마포구 합정동\t존재",
        "1144000000\t서울특별시 마포구\t존재",
    ]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="cp949", newline="")

    assert build_dong_index(path) == {("11440", "합정동"): "1144012200"}


def test_write_csv(tmp_path):
    path = tmp_path / "out" / "rent.csv"
    detached = parse_item(
        make_item(
            sggCd="11440",
            umdNm="연남동",
            deposit="14,600",
            monthlyRent="0",
            totalFloorAr="26",
            dealYear="2026",
            dealMonth="11",
            dealDay="6",
        ),
        "DETACHED",
        DONG_INDEX,
    )

    write_csv([parse_item(apt_item(), "APT", DONG_INDEX), detached], path)

    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["deposit_manwon"] == "20000"
    assert rows[0]["deal_date"] == "2026-11-09"
    assert rows[1]["floor"] == ""
    assert rows[1]["area_basis"] == "CONTRACT"
