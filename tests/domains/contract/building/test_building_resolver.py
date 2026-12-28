"""건축물대장 대상 건물·호실 확정 테스트. 건축물대장 호출은 가짜 fetcher로 바꿔 넣는다."""

import pytest

from app.domains.contract.building.building_ledger import (
    BuildingLedgerAPIError,
    IncompleteResultError,
)
from app.domains.contract.building.building_resolver import (
    APARTMENT,
    DONG_MATCHED,
    DONG_NOT_GIVEN,
    DONG_NOT_VERIFIED,
    HO_MATCHED,
    HO_NOT_APPLICABLE,
    MULTI_FAMILY,
    NON_RESIDENTIAL,
    REASON_BUILDING_NOT_FOUND,
    REASON_DONG_AMBIGUOUS,
    REASON_DONG_NOT_FOUND,
    REASON_DONG_REQUIRED,
    REASON_HO_AMBIGUOUS,
    REASON_HO_NOT_FOUND,
    REASON_HO_REQUIRED,
    REASON_NO_UNIT_LEDGER,
    STATUS_ERROR,
    STATUS_LEDGER_NOT_FOUND,
    STATUS_NOT_MATCHED,
    STATUS_OK,
    STATUS_UNSUPPORTED,
    _find_units,
    _is_default_dong_name,
    classify_building,
    floor_no,
    is_basement,
    resolve_building,
)


def test_is_default_dong_name_true_only_for_default_names():
    assert _is_default_dong_name("주건축물제1동")
    assert _is_default_dong_name("주건축물 1동")
    assert not _is_default_dong_name("101동")
    assert not _is_default_dong_name(None)


def test_find_units_matches_normalized_ho():
    units = [{"hoNm": "제1203호"}, {"hoNm": "1204호"}, {"hoNm": "지하1호"}]

    assert _find_units("1203", units) == [{"hoNm": "제1203호"}]
    assert _find_units("B1호", units) == [{"hoNm": "지하1호"}]


def test_find_units_returns_empty_when_input_is_blank():
    assert _find_units("  ", [{"hoNm": "1203호"}]) == []


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"flrGbCd": "10"}, True),
        ({"flrGbCd": "20"}, False),
        ({"flrGbCd": "30"}, False),
        ({"flrGbCdNm": "지하"}, True),
        ({"flrGbCdNm": "옥탑"}, False),
        ({}, None),
    ],
)
def test_is_basement_uses_code_then_name(item, expected):
    assert is_basement(item) is expected


def test_floor_no_returns_int_or_none():
    assert floor_no({"flrNo": "12"}) == 12
    assert floor_no({"flrNo": ""}) is None
    assert floor_no({}) is None


# --- classify_building -------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ({"mainPurpsCdNm": "공동주택", "etcPurps": "아파트", "regstrGbCd": "2"}, (APARTMENT, True)),
        (
            {"mainPurpsCdNm": "단독주택", "etcPurps": "다가구주택", "regstrGbCd": "1"},
            (MULTI_FAMILY, False),
        ),
        ({"mainPurpsCdNm": "제2종근린생활시설", "regstrGbCdNm": "일반"}, (NON_RESIDENTIAL, False)),
        ({"mainPurpsCdNm": "공동주택", "etcPurps": "아파트"}, (APARTMENT, None)),
    ],
)
def test_classify_building_returns_type_and_collective(title, expected):
    assert classify_building(title) == expected


# --- resolve_building ---------------------------------------------------------

APT_101 = {
    "mgmBldrgstPk": "T-101",
    "dongNm": "101동",
    "mainAtchGbCd": "0",
    "mainPurpsCdNm": "공동주택",
    "etcPurps": "아파트",
    "regstrGbCd": "2",
    "bldNm": "테스트아파트",
}
APT_102 = {**APT_101, "mgmBldrgstPk": "T-102", "dongNm": "102동"}
STORAGE = {"mgmBldrgstPk": "T-S", "mainAtchGbCd": "1", "mainPurpsCdNm": "창고시설"}
HOUSE = {
    "mgmBldrgstPk": "T-H",
    "dongNm": "",
    "mainAtchGbCd": "0",
    "mainPurpsCdNm": "단독주택",
    "etcPurps": "다가구주택",
    "regstrGbCd": "1",
    "totArea": "330.5",
    "platPlc": "서울특별시 마포구 서교동 9999-1번지",  # 대지위치 (합성 주소)
}
UNIT_1203 = {
    "mgmBldrgstPk": "U-1203",
    "dongNm": "101동",
    "hoNm": "1203호",
    "flrGbCd": "20",
    "flrNo": "12",
}


def make_fetcher(responses: dict):
    """오퍼레이션 키별 응답(목록 또는 예외)을 돌려주는 가짜 fetcher. 호출 기록도 남긴다."""
    calls: list[tuple[str, dict]] = []

    async def fetcher(key, address, *, client=None, **kwargs):
        calls.append((key, kwargs))
        value = responses.get(key, [])
        if isinstance(value, Exception):
            raise value
        return value

    fetcher.calls = calls
    return fetcher


@pytest.mark.anyio
async def test_resolve_collective_unit_success(address):
    fetcher = make_fetcher(
        {
            "title": [APT_101, APT_102, STORAGE],
            "expos": [UNIT_1203, {**UNIT_1203, "mgmBldrgstPk": "U-1204", "hoNm": "1204호"}],
            "expos_pubuse_area": [
                {
                    "mgmBldrgstPk": "U-1203",
                    "exposPubuseGbCd": "1",
                    "area": "59.9",
                    "mainPurpsCdNm": "아파트",
                },
                {"mgmBldrgstPk": "U-1203", "exposPubuseGbCd": "2", "area": "20.1"},
                {"mgmBldrgstPk": "U-9999", "exposPubuseGbCd": "1", "area": "84.0"},
            ],
        }
    )

    result = await resolve_building(address, dong="101", ho="제1203호", fetcher=fetcher)

    assert result.status == STATUS_OK
    assert (result.building_type, result.is_collective) == (APARTMENT, True)
    assert (result.dong_check, result.ho_check) == (DONG_MATCHED, HO_MATCHED)
    assert result.unit["floor_no"] == 12
    assert result.unit["is_basement"] is False
    assert result.unit["exclusive_area"] == 59.9
    assert result.unit["common_area"] == 20.1
    assert ("expos", {"extra_params": {"dongNm": "101동"}, "max_pages": 50}) in fetcher.calls


@pytest.mark.anyio
async def test_resolve_general_building_collects_floors(address):
    floors = [
        {"mgmBldrgstPk": "T-H", "flrGbCd": "10", "flrNo": "1", "flrNoNm": "지1층", "area": "50"},
        {"mgmBldrgstPk": "OTHER", "flrGbCd": "20", "flrNo": "1", "area": "99"},
    ]
    fetcher = make_fetcher({"title": [HOUSE], "floor": floors})

    result = await resolve_building(address, ho="201호", fetcher=fetcher)

    assert result.status == STATUS_OK
    assert (result.building_type, result.is_collective) == (MULTI_FAMILY, False)
    assert (result.dong_check, result.ho_check) == (DONG_NOT_GIVEN, HO_NOT_APPLICABLE)
    assert result.building["total_area"] == 330.5
    assert result.building["jibun_address"] == "서울특별시 마포구 서교동 9999-1번지"
    assert result.building["floors"] == [
        {
            "floor": "지1층",
            "is_basement": True,
            "purpose": {"code": "", "name": "", "etc": ""},
            "area": 50.0,
        }
    ]


@pytest.mark.anyio
async def test_resolve_uses_registry_dong_ho_when_input_missing(address):
    fetcher = make_fetcher({"title": [APT_101, APT_102], "expos": [UNIT_1203]})

    result = await resolve_building(
        address, registry={"dong": "101동", "ho": "1203호"}, fetcher=fetcher
    )

    assert result.status == STATUS_OK
    assert (result.dong_input, result.ho_input) == ("101동", "1203호")


@pytest.mark.anyio
async def test_resolve_single_building_with_default_dong_name_is_not_verified(address):
    house = {**HOUSE, "dongNm": "주건축물제1동"}
    fetcher = make_fetcher({"title": [house]})

    result = await resolve_building(address, dong="A동", fetcher=fetcher)

    assert result.status == STATUS_OK
    assert result.dong_check == DONG_NOT_VERIFIED


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("titles", "dong", "reason"),
    [
        ([STORAGE], None, REASON_BUILDING_NOT_FOUND),
        ([APT_101, APT_102], None, REASON_DONG_REQUIRED),
        ([APT_101, APT_102], "103동", REASON_DONG_NOT_FOUND),
        ([APT_101, {**APT_101, "mgmBldrgstPk": "T-dup"}], "101동", REASON_DONG_AMBIGUOUS),
        ([APT_101], "102동", REASON_DONG_NOT_FOUND),
    ],
)
async def test_resolve_stops_when_building_cannot_be_fixed(address, titles, dong, reason):
    result = await resolve_building(
        address, dong=dong, ho="1203", fetcher=make_fetcher({"title": titles})
    )

    assert result.status == STATUS_NOT_MATCHED
    assert result.reason == reason


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("expos", "ho", "reason"),
    [
        ([UNIT_1203], None, REASON_HO_REQUIRED),
        ([], "1203", REASON_NO_UNIT_LEDGER),
        ([UNIT_1203], "1204", REASON_HO_NOT_FOUND),
        ([UNIT_1203, {**UNIT_1203, "mgmBldrgstPk": "U-dup"}], "1203", REASON_HO_AMBIGUOUS),
    ],
)
async def test_resolve_stops_when_unit_cannot_be_fixed(address, expos, ho, reason):
    fetcher = make_fetcher({"title": [APT_101], "expos": expos})

    result = await resolve_building(address, ho=ho, fetcher=fetcher)

    assert result.status == STATUS_NOT_MATCHED
    assert result.reason == reason


@pytest.mark.anyio
async def test_resolve_returns_ledger_not_found_when_no_title(address):
    result = await resolve_building(address, fetcher=make_fetcher({"title": []}))

    assert result.status == STATUS_LEDGER_NOT_FOUND


@pytest.mark.anyio
async def test_resolve_returns_error_when_title_call_fails(address):
    fetcher = make_fetcher({"title": BuildingLedgerAPIError("HTTP 500")})

    result = await resolve_building(address, fetcher=fetcher)

    assert result.status == STATUS_ERROR
    assert result.raw["title_error"] == "HTTP 500"
    assert "raw" not in result.to_dict()


@pytest.mark.anyio
async def test_resolve_returns_error_when_unit_list_incomplete(address):
    fetcher = make_fetcher({"title": [APT_101], "expos": IncompleteResultError("expos", 6000, [])})

    result = await resolve_building(address, ho="1203", fetcher=fetcher)

    assert result.status == STATUS_ERROR
    assert "6000" in result.raw["expos_error"]


@pytest.mark.anyio
async def test_resolve_marks_missing_when_area_call_fails(address):
    fetcher = make_fetcher(
        {
            "title": [APT_101],
            "expos": [UNIT_1203],
            "expos_pubuse_area": BuildingLedgerAPIError("HTTP 500"),
        }
    )

    result = await resolve_building(address, ho="1203", fetcher=fetcher)

    assert result.status == STATUS_OK
    assert result.missing == ["expos_pubuse_area"]
    assert result.unit["exclusive_area"] is None


@pytest.mark.anyio
async def test_resolve_stops_when_collective_unknown(address):
    title = {k: v for k, v in APT_101.items() if k != "regstrGbCd"}

    result = await resolve_building(address, fetcher=make_fetcher({"title": [title]}))

    assert result.status == STATUS_UNSUPPORTED


@pytest.mark.anyio
async def test_resolve_stops_when_type_not_supported(address):
    fetcher = make_fetcher({"title": [HOUSE]})

    result = await resolve_building(address, supported_types={APARTMENT}, fetcher=fetcher)

    assert result.status == STATUS_UNSUPPORTED
    assert result.building_type == MULTI_FAMILY


@pytest.mark.anyio
async def test_resolve_does_not_filter_units_by_default_dong_name(address):
    title = {**APT_101, "dongNm": "주건축물제1동"}
    unit = {**UNIT_1203, "dongNm": ""}
    fetcher = make_fetcher({"title": [title], "expos": [unit]})

    result = await resolve_building(address, ho="1203", fetcher=fetcher)

    assert result.status == STATUS_OK
    assert ("expos", {"extra_params": {"dongNm": ""}, "max_pages": 50}) in fetcher.calls


@pytest.mark.anyio
async def test_resolve_treats_suffix_only_ho_as_missing(address):
    fetcher = make_fetcher({"title": [APT_101], "expos": [UNIT_1203]})

    result = await resolve_building(address, ho="호", fetcher=fetcher)

    assert result.status == STATUS_NOT_MATCHED
    assert result.reason == REASON_HO_REQUIRED
    assert result.ho_input is None
