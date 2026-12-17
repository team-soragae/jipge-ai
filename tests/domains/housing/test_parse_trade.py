"""매매 원본 정리 테스트. 실제 응답 모양을 본뜬 가짜 XML로 검증한다."""

import csv
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date

import pytest

from app.domains.housing.batch.parse_rent import SkipItem
from app.domains.housing.batch.parse_trade import (
    SaleTransaction,
    parse_all,
    parse_item,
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
        "jibun": "123-4",
        "dealAmount": "103,000",
        "excluUseAr": "59.993",
        "floor": "12",
        "dealYear": "2026",
        "dealMonth": "11",
        "dealDay": "9",
        "dealingGbn": "중개거래",
        "landLeaseholdGbn": "N",
        "cdealType": " ",
    }
    tags.update(overrides)
    return make_item(**tags)


def detached_item(**overrides: str) -> ET.Element:
    tags = {
        "sggCd": "11440",
        "umdNm": "연남동",
        "jibun": "2**",
        "dealAmount": "200,000",
        "totalFloorAr": "165.456",
        "plottageAr": "120.5",
        "houseType": "다가구",
        "dealYear": "2026",
        "dealMonth": "10",
        "dealDay": "30",
        "dealingGbn": "중개거래",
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


def test_parse_item_apartment():
    row = parse_item(apt_item(), "APT", DONG_INDEX)

    assert row == SaleTransaction(
        bjd_code="1144012200",
        building_type="APT",
        building_name="합정아파트",
        jibun="123-4",
        exclusive_area=59.99,
        floor=12,
        price_manwon=103000,
        deal_date=date(2026, 11, 9),
    )


def test_parse_item_detached_uses_total_floor_area_and_hides_masked_jibun():
    row = parse_item(detached_item(), "DETACHED", DONG_INDEX)

    assert row.exclusive_area == 165.46
    assert row.jibun is None
    assert row.building_name is None
    assert row.floor is None


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"cdealType": "O", "cdealDay": "26.11.20"}, "계약 해제"),
        ({"dealingGbn": "직거래"}, "직거래"),
        ({"landLeaseholdGbn": "Y"}, "토지임대부"),
        ({"umdNm": "없는동"}, "법정동 없음"),
        ({"dealAmount": " "}, "금액·날짜 오류"),
        ({"dealAmount": "0"}, "금액·날짜 오류"),
        ({"dealMonth": "13"}, "금액·날짜 오류"),
        ({"excluUseAr": ""}, "면적 없음"),
        ({"excluUseAr": "0"}, "면적 없음"),
    ],
)
def test_parse_item_skips_non_market_or_invalid(overrides, reason):
    with pytest.raises(SkipItem, match=reason):
        parse_item(apt_item(**overrides), "APT", DONG_INDEX)


def test_parse_item_missing_building_name_is_none():
    item = apt_item(aptNm="", mhouseNm=" ")
    assert parse_item(item, "ROW_HOUSE", DONG_INDEX).building_name is None


def test_parse_all_counts_excluded(tmp_path):
    (tmp_path / "APT" / "11440").mkdir(parents=True)
    (tmp_path / "APT" / "11440" / "202611_p1.xml").write_text(
        response_xml([apt_item(), apt_item(dealingGbn="직거래"), apt_item(cdealType="O")]),
        encoding="utf-8",
    )
    (tmp_path / "DETACHED" / "11440").mkdir(parents=True)
    (tmp_path / "DETACHED" / "11440" / "202610_p1.xml").write_text(
        response_xml([detached_item()]), encoding="utf-8"
    )

    rows, skipped = parse_all(tmp_path, DONG_INDEX)

    assert [r.building_type for r in rows] == ["APT", "DETACHED"]
    assert skipped == Counter({"직거래": 1, "계약 해제": 1})


def test_write_csv(tmp_path):
    path = tmp_path / "out" / "sale.csv"
    rows = [
        parse_item(apt_item(), "APT", DONG_INDEX),
        parse_item(detached_item(), "DETACHED", DONG_INDEX),
    ]

    write_csv(rows, path)

    with path.open(encoding="utf-8", newline="") as f:
        result = list(csv.DictReader(f))
    assert list(result[0]) == [
        "bjd_code",
        "building_type",
        "building_name",
        "jibun",
        "exclusive_area",
        "floor",
        "price_manwon",
        "deal_date",
    ]
    assert result[0]["price_manwon"] == "103000"
    assert result[0]["deal_date"] == "2026-11-09"
    assert result[1]["jibun"] == ""
    assert result[1]["building_name"] == ""
