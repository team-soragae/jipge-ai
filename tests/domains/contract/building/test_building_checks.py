"""건축물 확인 항목(용도 확인, 등기부 주소 일치) 테스트. 주소는 모두 합성 값이다."""

import pytest

from app.domains.contract.building.building_checks import (
    NOTE_BASEMENT,
    NOTE_MULTI_TENANT,
    NOTE_OFFICETEL,
    check_building,
    judge_address_match,
    judge_building_use,
)
from app.domains.contract.building.building_resolver import (
    APARTMENT,
    MULTI_FAMILY,
    MULTI_HOUSING,
    MULTIPLEX,
    NON_RESIDENTIAL,
    OFFICETEL,
    OTHER,
    STATUS_ERROR,
    STATUS_LEDGER_NOT_FOUND,
    STATUS_NOT_MATCHED,
    STATUS_OK,
    STATUS_UNSUPPORTED,
    ResolveResult,
)
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    aggregate,
)

# 건축물대장 대지위치(platPlc). 업로드 주소 코드로 조회한 필지다
LEDGER_JIBUN = "서울특별시 마포구 서교동 9999-1번지"
# 업로드 표시 주소
INPUT_ADDRESS = "서울특별시 마포구 월드컵로 999"


def _purpose(name: str, code: str = "") -> dict[str, str]:
    return {"code": code, "name": name, "etc": ""}


def _collective(
    building_type: str = APARTMENT,
    unit_purposes: list[dict[str, str]] | None = None,
    *,
    is_basement: bool | None = False,
    extra_lot_count: int | None = 0,
    jibun_address: str = LEDGER_JIBUN,
) -> ResolveResult:
    return ResolveResult(
        status=STATUS_OK,
        building_type=building_type,
        is_collective=True,
        building={
            "purpose": _purpose(building_type),
            "jibun_address": jibun_address,
            "extra_lot_count": extra_lot_count,
        },
        unit={
            "ho": "1203",
            "is_basement": is_basement,
            "purposes": unit_purposes if unit_purposes is not None else [_purpose("아파트")],
        },
        ho_input="1203",
    )


def _general(
    building_type: str | None, purpose_name: str = "", ho_input: str | None = None
) -> ResolveResult:
    return ResolveResult(
        status=STATUS_OK,
        building_type=building_type,
        is_collective=False,
        building={"purpose": _purpose(purpose_name), "jibun_address": LEDGER_JIBUN},
        ho_input=ho_input,
    )


def _registry(address: object, status: str = "EXTRACTED") -> list[dict[str, object]]:
    return [{"key": "address", "value": address, "source": "PDF_TEXT", "status": status}]


def _match(
    registry_address: object,
    *,
    resolved: ResolveResult | None = None,
    address: str | None = INPUT_ADDRESS,
    dong: str | None = "101동",
    ho: str | None = "1203",
):
    return judge_address_match(
        _registry(registry_address),
        resolved or _collective(),
        address=address,
        dong=dong,
        ho=ho,
    )


def _no_input(resolved: ResolveResult, registry=None):
    return check_building(resolved, registry or [], address=None, dong=None, ho=None)


# ---------------------------------------------------------------------------
# 용도 확인
# ---------------------------------------------------------------------------


def test_use_is_no_signal_when_unit_is_residential():
    finding = judge_building_use(_collective())

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.reason_code == "CONTRACT_BUILDING_USE_RESIDENTIAL"
    assert finding.values == {"buildingType": APARTMENT, "useTypes": [APARTMENT]}
    assert finding.action_key is None


def test_use_is_check_needed_when_unit_is_non_residential():
    """아파트 단지 안 상가 호실처럼 호실 용도가 비주거면 확인 필요다."""
    finding = judge_building_use(_collective(APARTMENT, [_purpose("제2종근린생활시설")]))

    assert finding.level == LEVEL_CHECK_NEEDED
    assert finding.reason_code == "CONTRACT_BUILDING_USE_NON_RESIDENTIAL"
    assert finding.action_key == "CHECK_RESIDENTIAL_USE"


def test_use_is_mixed_when_unit_has_residential_and_non_residential():
    finding = judge_building_use(
        _collective(MULTIPLEX, [_purpose("다세대주택"), _purpose("제1종근린생활시설")])
    )

    assert finding.level == LEVEL_CHECK_NEEDED
    assert finding.reason_code == "CONTRACT_BUILDING_USE_MIXED"


def test_use_follows_building_when_unit_purpose_is_generic():
    """호실 용도가 '공동주택'처럼 종류가 드러나지 않으면 건물 유형을 따른다."""
    finding = judge_building_use(_collective(APARTMENT, [_purpose("공동주택")]))

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values == {"buildingType": APARTMENT, "useTypes": [APARTMENT]}


def test_use_is_mixed_when_unit_has_generic_and_non_residential():
    """'공동주택'을 빼지 않고 주거로 봐서, 근린생활시설과 섞이면 섞임으로 나온다."""
    finding = judge_building_use(
        _collective(APARTMENT, [_purpose("공동주택"), _purpose("제1종근린생활시설")])
    )

    assert finding.reason_code == "CONTRACT_BUILDING_USE_MIXED"
    assert finding.values["useTypes"] == sorted([APARTMENT, NON_RESIDENTIAL])


def test_use_is_residential_when_generic_unit_in_non_residential_building():
    """상가 건물의 '공동주택' 호실은 건물 유형(비주거)이 아니라 호실 용도(주거)를 따른다."""
    finding = judge_building_use(_collective(NON_RESIDENTIAL, [_purpose("공동주택")]))

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values["useTypes"] == [MULTIPLEX]


@pytest.mark.parametrize(
    "unit_purposes",
    [
        [],  # 호실 용도 조회 실패(expos_pubuse_area)면 목록이 비어 있다
        [_purpose("")],  # 용도 값이 비어 있음
    ],
)
def test_use_is_unknown_when_collective_unit_purposes_missing(unit_purposes):
    """집합건물은 호실 용도가 없으면 건물 유형으로 대신하지 않는다.

    주상복합(건물 주용도 공동주택)의 상가 호실이 주거로 나오지 않게 한다.
    """
    finding = judge_building_use(_collective(APARTMENT, unit_purposes))

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_BUILDING_USE_UNREADABLE"


def test_notes_skip_officetel_when_collective_unit_purposes_missing():
    """호실 용도를 모르면 오피스텔 안내도 하지 않는다."""
    assert _no_input(_collective(OFFICETEL, [])).notes == ()


def test_use_is_residential_when_unit_is_officetel_code():
    """용도 이름이 '업무시설'이어도 오피스텔 코드면 주거 유형으로 본다."""
    finding = judge_building_use(_collective(OFFICETEL, [_purpose("업무시설", code="14202")]))

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values == {"buildingType": OFFICETEL, "useTypes": [OFFICETEL]}


@pytest.mark.parametrize(
    ("building_type", "purpose_name", "expected"),
    [
        (MULTI_FAMILY, "단독주택", LEVEL_NO_SIGNAL),
        (MULTI_HOUSING, "단독주택", LEVEL_NO_SIGNAL),
        (NON_RESIDENTIAL, "제2종근린생활시설", LEVEL_CHECK_NEEDED),
        (OTHER, "교육연구시설", LEVEL_CHECK_NEEDED),
    ],
)
def test_use_judges_building_when_general(building_type, purpose_name, expected):
    assert judge_building_use(_general(building_type, purpose_name)).level == expected


def test_use_is_unknown_when_purpose_is_empty():
    """용도가 비어 기타(OTHER)로 분류된 건물은 비주거로 보지 않는다."""
    finding = judge_building_use(_general(OTHER, ""))

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_BUILDING_USE_UNREADABLE"


@pytest.mark.parametrize(
    "status", [STATUS_NOT_MATCHED, STATUS_LEDGER_NOT_FOUND, STATUS_ERROR, STATUS_UNSUPPORTED]
)
def test_use_is_unknown_when_not_resolved(status):
    finding = judge_building_use(ResolveResult(status=status, building_type=NON_RESIDENTIAL))

    assert finding.level == LEVEL_UNKNOWN
    assert finding.values is None


# ---------------------------------------------------------------------------
# 등기부 주소 일치: 같은 경우
# ---------------------------------------------------------------------------


def test_address_is_same_when_road_dong_ho_match():
    """도로명 주소 등기부. 시도 이름이 짧게('서울') 적혀도 같은 지역으로 본다.

    동·호 숫자(101동 1203호)를 지번으로 잘못 읽지 않는다.
    """
    finding = _match("서울 마포구 월드컵로 999, ○○아파트 101동 1203호")

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_SAME"
    assert finding.values == {"compared": ["DONG", "HO", "ROAD"], "different": []}


def test_address_is_same_when_jibun_matches_ledger():
    finding = _match(
        "서울특별시 마포구 서교동 9999-1 ○○아파트 제101동 제12층 제1203호",
        address=None,
        dong="101",
        ho="1203호",
    )

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values == {"compared": ["DONG", "HO", "JIBUN"], "different": []}


def test_address_reads_road_when_registry_has_jibun_and_road():
    """등기부에 지번·도로명 주소가 같이 적혀 있으면 둘 다 비교한다."""
    finding = _match(
        "서울특별시 마포구 서교동 9999-1 서울특별시 마포구 월드컵로 999 제101동 제1203호"
    )

    assert finding.values == {"compared": ["DONG", "HO", "JIBUN", "ROAD"], "different": []}


def test_address_matches_basement_ho_written_differently():
    """등기부 '지하101호'와 입력 'B101'은 같은 호실이다."""
    finding = _match("서울 마포구 월드컵로 999 제지하101호", dong=None, ho="B101")

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values["compared"] == ["HO", "ROAD"]


def test_address_compares_road_with_gil():
    finding = _match(
        "서울특별시 마포구 월드컵로12길 999 ○○빌라 201호",
        address="서울특별시 마포구 월드컵로12길 999 (서교동)",
        dong=None,
        ho="201",
    )

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values["compared"] == ["HO", "ROAD"]


# ---------------------------------------------------------------------------
# 등기부 주소 일치: 다른 경우
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("registry_address", "different"),
    [
        ("서울 마포구 월드컵로 999, ○○아파트 101동 1204호", ["HO"]),
        ("서울 마포구 월드컵로 999, ○○아파트 102동 1203호", ["DONG"]),
        ("서울 마포구 월드컵로 12, ○○아파트 101동 1203호", ["ROAD"]),
        ("서울 마포구 월드컵로 999-1, ○○아파트 101동 1203호", ["ROAD"]),
    ],
)
def test_address_is_signal_when_part_differs(registry_address, different):
    finding = _match(registry_address)

    assert finding.level == LEVEL_SIGNAL
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_DIFFERENT"
    assert finding.values["different"] == different
    assert finding.action_key == "CHECK_REGISTRY_ADDRESS"


def test_address_is_signal_when_jibun_differs_in_single_lot():
    finding = _match("서울특별시 마포구 서교동 9998 제101동 제1203호")

    assert finding.level == LEVEL_SIGNAL
    assert finding.values["different"] == ["JIBUN"]


@pytest.mark.parametrize(
    "registry_address",
    [
        # 같은 구, 다른 법정동
        "서울특별시 마포구 합정동 9999-1 제101동 제1203호",
        # 다른 구, 다른 법정동
        "서울특별시 관악구 봉천동 9999-1 제101동 제1203호",
    ],
)
def test_address_is_signal_when_same_jibun_in_other_legal_dong(registry_address):
    """지번 번호(9999-1)가 같아도 법정동이 다르면 다른 필지다."""
    finding = _match(registry_address)

    assert finding.level == LEVEL_SIGNAL
    assert finding.values == {"compared": ["DONG", "HO", "JIBUN"], "different": ["JIBUN"]}


@pytest.mark.parametrize(
    ("registry_address", "input_address"),
    [
        # 같은 시도, 다른 시군구
        ("서울특별시 관악구 가상로 999 제201호", "서울특별시 마포구 가상로 999"),
        # 다른 시도, 같은 시군구 이름(중구)
        ("부산광역시 중구 가상대로 999 제201호", "대구광역시 중구 가상대로 999"),
    ],
)
def test_address_is_signal_when_same_road_in_other_sigungu(registry_address, input_address):
    """도로명·건물번호가 같아도 시도·시군구가 다르면 다른 건물이다."""
    finding = _match(registry_address, address=input_address, dong=None, ho="201")

    assert finding.level == LEVEL_SIGNAL
    assert finding.values == {"compared": ["HO", "ROAD"], "different": ["ROAD"]}


def test_address_is_check_needed_when_jibun_differs_in_multi_lot():
    """여러 필지 건물은 등기부에 다른 필지 지번이 적힐 수 있다."""
    finding = _match(
        "서울특별시 마포구 서교동 9998 제101동 제1203호",
        resolved=_collective(extra_lot_count=2),
    )

    assert finding.level == LEVEL_CHECK_NEEDED
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_MULTI_LOT"
    assert finding.action_key == "CHECK_REGISTRY_LOT"


def test_address_is_check_needed_when_registry_says_extra_lots():
    """대장 외필지 수가 0이어도 등기부 주소에 '외 N필지'가 있으면 여러 필지 건물로 본다."""
    finding = _match(
        "서울특별시 마포구 서교동 9998 외 2필지 제101동 제1203호",
        resolved=_collective(extra_lot_count=0),
    )

    assert finding.level == LEVEL_CHECK_NEEDED
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_MULTI_LOT"
    assert finding.values == {"compared": ["DONG", "HO", "JIBUN"], "different": ["JIBUN"]}


def test_address_is_check_needed_when_registry_says_extra_lots_and_ledger_unknown():
    """대장의 외필지 수를 몰라도(None) 등기부의 '외 N필지'로 여러 필지 건물임을 안다."""
    finding = _match(
        "서울특별시 마포구 서교동 9998 외 1필지 제101동 제1203호",
        resolved=_collective(extra_lot_count=None),
    )

    assert finding.level == LEVEL_CHECK_NEEDED


def test_address_is_signal_when_multi_lot_and_ho_also_differs():
    finding = _match(
        "서울특별시 마포구 서교동 9998 제101동 제1204호",
        resolved=_collective(extra_lot_count=2),
    )

    assert finding.level == LEVEL_SIGNAL
    assert finding.values["different"] == ["HO", "JIBUN"]


@pytest.mark.parametrize(
    ("ledger_jibun", "expected"),
    [
        ("경기도 가상군 가상면 가상리 산12-3", LEVEL_NO_SIGNAL),
        # 산이 아닌 같은 번호
        ("경기도 가상군 가상면 가상리 12-3", LEVEL_SIGNAL),
        # 같은 리 이름, 다른 면
        ("경기도 가상군 다른면 가상리 산12-3", LEVEL_SIGNAL),
    ],
)
def test_address_compares_mountain_jibun_and_myeon(ledger_jibun, expected):
    finding = _match(
        "경기도 가상군 가상면 가상리 산 12-3",
        resolved=_collective(jibun_address=ledger_jibun),
        address=None,
        dong=None,
        ho=None,
    )

    assert finding.level == expected
    assert finding.values["compared"] == ["JIBUN"]


# ---------------------------------------------------------------------------
# 등기부 주소 일치: 비교하지 않는 경우
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "registry_address",
    [
        # 시도 없음
        "서교동 9999-1 월드컵로 999 제101동 제1203호",
        # 시군구 없음(OCR 누락). 비교하면 같은 건물도 다르다고 보게 된다
        "서울특별시 서교동 9999-1 월드컵로 999 제101동 제1203호",
    ],
)
def test_address_skips_jibun_and_road_without_region(registry_address):
    """시도·시군구를 읽지 못하면 지번·도로명은 비교하지 않는다. 동·호만 같으면 확인 불가다."""
    finding = _match(registry_address)

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_UNREADABLE"
    assert finding.values == {"compared": ["DONG", "HO"], "different": []}


def test_address_is_unknown_when_only_dong_ho_match():
    """흔한 동·호 번호가 같다는 것만으로는 같은 집이라 할 수 없다."""
    finding = _match("○○아파트 제101동 제1203호")

    assert finding.level == LEVEL_UNKNOWN
    assert finding.values == {"compared": ["DONG", "HO"], "different": []}


def test_address_is_signal_when_only_ho_compared_and_differs():
    """위치를 못 읽었어도 호수가 다르면 계약할 호실의 등기부가 아니다."""
    finding = _match("○○아파트 제101동 제1204호")

    assert finding.level == LEVEL_SIGNAL
    assert finding.values == {"compared": ["DONG", "HO"], "different": ["HO"]}


def test_address_compares_sejong_without_sigungu():
    """세종특별자치시는 시군구가 없어 시도만으로 지역을 확인한다."""
    finding = _match(
        "세종특별자치시 가상동 9999-1 세종특별자치시 가상로 999 제201호",
        resolved=_collective(jibun_address="세종특별자치시 가상동 9999-1번지"),
        address="세종특별자치시 가상로 999",
        dong=None,
        ho="201",
    )

    assert finding.level == LEVEL_NO_SIGNAL
    assert finding.values == {"compared": ["HO", "JIBUN", "ROAD"], "different": []}


def test_address_skips_jibun_when_ledger_has_no_jibun_address():
    finding = _match(
        "서울특별시 마포구 서교동 125",
        resolved=ResolveResult(status=STATUS_ERROR),
        address=None,
        dong=None,
        ho=None,
    )

    assert finding.level == LEVEL_UNKNOWN


def test_address_skips_single_hangul_dong():
    """한 글자 법정동(명동 등)은 건물 동으로 보지 않아 동을 비교하지 않는다."""
    finding = _match(
        "서울특별시 중구 명동 999",
        resolved=_collective(jibun_address="서울특별시 중구 명동 999번지"),
        address=None,
        dong="101",
        ho=None,
    )

    assert finding.values == {"compared": ["JIBUN"], "different": []}


def test_address_skips_ho_when_input_has_no_ho():
    finding = _match("서울 마포구 월드컵로 999, ○○아파트 101동 1203호", dong=None, ho=None)

    assert finding.values["compared"] == ["ROAD"]


@pytest.mark.parametrize(
    "registry",
    [
        [],
        _registry(None, status="EMPTY"),
        _registry("서울 마포구 월드컵로 999", status="EMPTY"),
        _registry(["서울 마포구"]),
    ],
)
def test_address_is_unknown_when_registry_address_unreadable(registry):
    finding = judge_address_match(
        registry, _collective(), address=INPUT_ADDRESS, dong=None, ho=None
    )

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_UNREADABLE"


def test_address_is_unknown_when_nothing_comparable():
    finding = _match("서울 마포구")

    assert finding.level == LEVEL_UNKNOWN
    assert finding.reason_code == "CONTRACT_ADDRESS_MATCH_UNREADABLE"


# ---------------------------------------------------------------------------
# 참고 안내와 진입점
# ---------------------------------------------------------------------------


def test_notes_officetel_and_basement_when_collective():
    resolved = _collective(OFFICETEL, [_purpose("오피스텔")], is_basement=True)

    assert _no_input(resolved).notes == (NOTE_OFFICETEL, NOTE_BASEMENT)


def test_notes_skip_basement_when_general():
    """일반건축물은 입력한 호수가 지하 표기여도 지하 안내를 하지 않는다(대장으로 확인 불가)."""
    notes = _no_input(_general(MULTI_FAMILY, "단독주택", ho_input="지하1호")).notes

    assert notes == (NOTE_MULTI_TENANT,)


def test_notes_empty_when_not_resolved():
    assert _no_input(ResolveResult(status=STATUS_ERROR, building_type=MULTI_FAMILY)).notes == ()


def test_findings_join_aggregate_without_notes():
    """건축물 확인 항목은 등기부 항목과 같이 집계된다. 참고 안내는 개수에 들어가지 않는다."""
    checks = check_building(
        _collective(OFFICETEL, [_purpose("오피스텔")]),
        _registry("서울특별시 마포구 월드컵로 999, ○○오피스텔 1204호"),
        address=INPUT_ADDRESS,
        dong=None,
        ho="1203",
    )
    summary = aggregate(list(checks.findings))

    assert [f.code for f in checks.findings] == ["BUILDING_USE", "ADDRESS_MATCH"]
    assert checks.notes == (NOTE_OFFICETEL,)
    assert summary.overall_level == LEVEL_SIGNAL
    assert (summary.counts.signal, summary.counts.check_needed, summary.counts.unknown) == (1, 0, 0)
