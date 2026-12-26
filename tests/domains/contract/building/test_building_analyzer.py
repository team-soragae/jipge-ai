"""매매 시세 조회용 건물 유형·면적 정리 테스트."""

import pytest

from app.domains.contract.building.building_analyzer import (
    AREA_EXCLUSIVE,
    AREA_TOTAL,
    SaleTarget,
    to_sale_target,
)
from app.domains.contract.building.building_resolver import (
    APARTMENT,
    DETACHED,
    MULTI_FAMILY,
    MULTI_HOUSING,
    MULTIPLEX,
    NON_RESIDENTIAL,
    OFFICETEL,
    OTHER,
    ROW_HOUSE,
    STATUS_ERROR,
    STATUS_LEDGER_NOT_FOUND,
    STATUS_NOT_MATCHED,
    STATUS_OK,
    STATUS_UNSUPPORTED,
    ResolveResult,
)


def _purpose(name: str, etc: str = "", code: str = "") -> dict[str, str]:
    return {"code": code, "name": name, "etc": etc}


def _collective(
    building_type: str, unit_purposes: list[dict[str, str]], exclusive_area: float | None = 59.9
) -> ResolveResult:
    """집합건물 결과. 표제부 연면적은 일부러 크게 둬서 전용면적과 헷갈리지 않게 한다."""
    return ResolveResult(
        status=STATUS_OK,
        building_type=building_type,
        is_collective=True,
        building={"total_area": 12000.0},
        unit={"ho": "1203", "purposes": unit_purposes, "exclusive_area": exclusive_area},
    )


def _general(building_type: str | None, total_area: float | None = 210.5) -> ResolveResult:
    return ResolveResult(
        status=STATUS_OK,
        building_type=building_type,
        is_collective=False,
        building={"total_area": total_area},
    )


# ---------------------------------------------------------------------------
# 기본 대응
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("building_type", "unit_purpose", "expected"),
    [
        (APARTMENT, "아파트", "APT"),
        (MULTIPLEX, "다세대주택", "ROW_HOUSE"),
        (ROW_HOUSE, "연립주택", "ROW_HOUSE"),
        (OFFICETEL, "오피스텔", "OFFICETEL"),
    ],
)
def test_collective_uses_unit_exclusive_area(building_type, unit_purpose, expected):
    target = to_sale_target(_collective(building_type, [_purpose(unit_purpose)]))

    assert target == SaleTarget(expected, 59.9, AREA_EXCLUSIVE)


@pytest.mark.parametrize("building_type", [DETACHED, MULTI_FAMILY, MULTI_HOUSING])
def test_detached_uses_total_area(building_type):
    """단독·다가구는 시세 표 면적이 연면적이라 표제부 연면적을 쓴다."""
    assert to_sale_target(_general(building_type)) == SaleTarget("DETACHED", 210.5, AREA_TOTAL)


@pytest.mark.parametrize("building_type", [NON_RESIDENTIAL, OTHER, None])
def test_unsupported_building_type_is_none(building_type):
    assert to_sale_target(_general(building_type)) == SaleTarget()


@pytest.mark.parametrize(
    "status", [STATUS_NOT_MATCHED, STATUS_LEDGER_NOT_FOUND, STATUS_ERROR, STATUS_UNSUPPORTED]
)
def test_not_resolved_is_none(status):
    resolved = _collective(APARTMENT, [_purpose("아파트")])
    resolved.status = status

    assert to_sale_target(resolved) == SaleTarget()


# ---------------------------------------------------------------------------
# 집합건물: 호실 용도
# ---------------------------------------------------------------------------


def test_unit_purpose_wins_over_building_type():
    """주상복합: 건물은 아파트로 분류돼도 계약 호실이 오피스텔이면 오피스텔 시세를 쓴다."""
    resolved = _collective(APARTMENT, [_purpose("업무시설", etc="오피스텔")])

    assert to_sale_target(resolved).building_type == "OFFICETEL"


def test_officetel_detected_by_purpose_code():
    """전유부 용도 이름이 '업무시설'뿐이어도 용도 코드(14202)로 오피스텔을 알 수 있다."""
    resolved = _collective(OFFICETEL, [_purpose("업무시설", code="14202")])

    assert to_sale_target(resolved).building_type == "OFFICETEL"


@pytest.mark.parametrize("unit_purpose", ["제2종근린생활시설", "업무시설", "노유자시설"])
def test_non_residential_unit_is_none(unit_purpose):
    """아파트 단지 안의 상가·사무실·어린이집 호실은 아파트 시세로 보지 않는다."""
    resolved = _collective(APARTMENT, [_purpose(unit_purpose)])

    assert to_sale_target(resolved) == SaleTarget()


def test_mixed_unit_purposes_is_none():
    """한 호실에 주거·비주거 용도가 섞여 있으면 유형을 하나로 정할 수 없다."""
    resolved = _collective(MULTIPLEX, [_purpose("다세대주택"), _purpose("제1종근린생활시설")])

    assert to_sale_target(resolved) == SaleTarget()


@pytest.mark.parametrize(
    ("building_type", "expected"), [(APARTMENT, "APT"), (MULTIPLEX, "ROW_HOUSE")]
)
def test_generic_unit_purpose_follows_building_type(building_type, expected):
    """아파트 호실도 '공동주택'으로 올 수 있다. 이 이름만으로 다세대로 보지 않는다."""
    resolved = _collective(building_type, [_purpose("공동주택")])

    assert to_sale_target(resolved).building_type == expected


def test_generic_and_specific_unit_purposes():
    """'공동주택'은 건너뛰고 종류가 드러난 용도(다세대)로 정한다."""
    resolved = _collective(APARTMENT, [_purpose("다세대주택"), _purpose("공동주택")])

    assert to_sale_target(resolved).building_type == "ROW_HOUSE"


def test_empty_unit_purpose_follows_building_type():
    resolved = _collective(APARTMENT, [_purpose("")])

    assert to_sale_target(resolved).building_type == "APT"


def test_collective_without_unit_purpose_uses_building_type():
    """전유부 용도를 조회하지 못했으면 건물 유형으로 대신한다. 면적도 없으면 면적 보정 없이."""
    resolved = _collective(APARTMENT, [], exclusive_area=None)

    assert to_sale_target(resolved) == SaleTarget("APT")


# ---------------------------------------------------------------------------
# 면적
# ---------------------------------------------------------------------------


def test_detached_without_total_area():
    assert to_sale_target(_general(MULTI_FAMILY, total_area=None)) == SaleTarget("DETACHED")


def test_detached_in_collective_has_no_area():
    """집합건물 연면적은 건물 전체라 호실 시세에 쓰지 않는다(드문 경우)."""
    resolved = _collective(APARTMENT, [_purpose("단독주택")])

    assert to_sale_target(resolved) == SaleTarget("DETACHED")


def test_general_building_non_detached_has_no_area():
    """일반건축물은 호실 전용면적이 없다. 유형만 돌려주고 면적 보정은 하지 않는다."""
    assert to_sale_target(_general(MULTIPLEX)) == SaleTarget("ROW_HOUSE")
