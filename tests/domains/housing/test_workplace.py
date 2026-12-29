"""직장 위치 찾기 테스트. (ai #41)

찾는 규칙(resolve_workplace)은 DB 없이 작은 가짜 역·동 목록으로 확인한다.
DB 읽기(load_*)는 `-m db`로 실제 DB에 합성 데이터를 넣어 확인하고 트랜잭션을 되돌린다.
좌표는 계산하기 쉬운 가짜 값이다.
"""

import pytest

from app.db.session import dispose_engine, get_engine
from app.domains.housing.models import RegionDong, TransitStop
from app.domains.housing.workplace import (
    DongPlace,
    HousingAddressAmbiguousError,
    HousingAddressNotFoundError,
    HousingAddressOutOfRangeError,
    Station,
    WorkPlaceKind,
    load_dong_places,
    load_stations,
    resolve_workplace,
)

STATIONS = [
    Station("강남", 37.50, 127.03),
    Station("서울역", 37.55, 126.97),  # "역"까지가 원래 이름
    Station("신사", 37.52, 127.02),
    Station("목동", 37.53, 126.87),  # 역 이름 = 동 이름
]

DONGS = [
    DongPlace("1168010100", "강남구", "역삼동", 37.50, 127.04, ("역삼1동", "역삼2동")),
    DongPlace("1168010700", "강남구", "신사동", 37.52, 127.02, ("신사동",)),
    DongPlace("1138010300", "은평구", "신사동", 37.60, 126.91, ("신사1동", "신사2동")),
    DongPlace("1162010200", "관악구", "신림동", 37.48, 126.93, ("서원동", "신사동")),
    DongPlace("1147010100", "양천구", "목동", 37.54, 126.88, ("목1동", "목2동")),
    DongPlace("1144012000", "마포구", "서교동", 37.55, 126.92, ("서교동",)),
    DongPlace("1144012100", "마포구", "동교동", 37.56, 126.92, ("서교동",)),
    # 청운효자동: 법정동 두 개에 걸친 행정동 (실제는 10개, 테스트는 2개로 줄임)
    DongPlace("1111010100", "종로구", "청운동", 37.58, 126.96, ("청운효자동",)),
    DongPlace("1111010300", "종로구", "효자동", 37.60, 126.98, ("청운효자동",)),
]


def resolve(text: str):
    return resolve_workplace(text, STATIONS, DONGS)


# ---------- 지하철역 ----------


@pytest.mark.parametrize("text", ["강남역", "강남", "서울 강남역", "강남역 근처"])
def test_station_with_or_without_suffix(text):
    loc = resolve(text)

    assert loc.kind == WorkPlaceKind.STATION
    assert (loc.latitude, loc.longitude) == (37.50, 127.03)
    assert loc.label == "강남역"


def test_station_whose_name_ends_with_yeok():
    # DB 이름이 "서울역"이면 "역"을 떼지 않고도 찾고, 이름표에 "역"을 두 번 붙이지 않는다
    loc = resolve("서울역")

    assert loc.label == "서울역"


def test_station_before_dong():
    # "신사"는 역 이름이라 역이 먼저다. 동으로 찾고 싶으면 "신사동"이라고 말하면 된다
    assert resolve("신사").kind == WorkPlaceKind.STATION


def test_same_name_without_gu_is_station():
    # 역과 동 이름이 같으면(목동) 구가 없을 때는 역 위치
    loc = resolve("목동")

    assert loc.kind == WorkPlaceKind.STATION
    assert loc.label == "목동역"


def test_same_name_with_gu_is_dong():
    # 구를 붙여 말하면 동네를 뜻한다고 보고 동 중심
    loc = resolve("양천구 목동")

    assert loc.kind == WorkPlaceKind.DONG
    assert (loc.latitude, loc.longitude) == (37.54, 126.88)
    assert loc.label == "양천구 목동"


def test_station_with_gu_still_found():
    # 구와 함께 역 이름을 말해도 동 이름이 아니면 역으로 찾는다
    assert resolve("강남구 강남역").kind == WorkPlaceKind.STATION


# ---------- 법정동 ----------


@pytest.mark.parametrize("text", ["역삼동", "강남구 역삼동", "서울특별시 강남구 역삼동"])
def test_legal_dong(text):
    loc = resolve(text)

    assert loc.kind == WorkPlaceKind.DONG
    assert (loc.latitude, loc.longitude) == (37.50, 127.04)
    assert loc.label == "강남구 역삼동"


def test_legal_dong_name_wins_over_admin_dong():
    # "서교동"은 법정동이기도 해서, 행정동 서교동이 동교동에 걸쳐 있어도 법정동 서교동으로 찾는다
    loc = resolve("서교동")

    assert (loc.latitude, loc.longitude) == (37.55, 126.92)
    assert loc.label == "마포구 서교동"


def test_duplicate_legal_dong_asks_gu():
    with pytest.raises(HousingAddressAmbiguousError) as e:
        resolve("신사동")

    # 관악구 신사동은 행정동이지만 "관악구 신사동"으로 찾을 수 있어 후보에 넣는다
    assert e.value.detail == {"candidates": ["강남구 신사동", "관악구 신사동", "은평구 신사동"]}


def test_single_legal_dong_wins_over_adm_dong_elsewhere():
    # 실제: 법정동 삼성동은 강남구 하나, 관악구에는 행정동 삼성동(법정동 신림동)이 있다.
    # 대부분 강남구 삼성동을 뜻하므로 되묻지 않는다. 관악구는 구를 붙여 말하면 된다
    dongs = [
        DongPlace("1168010500", "강남구", "삼성동", 37.51, 127.06, ("삼성1동", "삼성2동")),
        DongPlace("1162010200", "관악구", "신림동", 37.48, 126.93, ("삼성동",)),
    ]

    assert resolve_workplace("삼성동", [], dongs).label == "강남구 삼성동"
    assert resolve_workplace("관악구 삼성동", [], dongs).label == "관악구 삼성동"


def test_duplicate_legal_dong_with_gu():
    assert resolve("은평구 신사동").label == "은평구 신사동"


# ---------- 행정동 ----------


def test_admin_dong_in_one_legal_dong():
    loc = resolve("역삼1동")

    assert (loc.latitude, loc.longitude) == (37.50, 127.04)
    assert loc.label == "강남구 역삼1동"


def test_admin_dong_with_new_name():
    # "서원동"이라는 법정동은 없고, 행정동 서원동은 법정동 신림동 안에 있다
    assert resolve("서원동").label == "관악구 서원동"


def test_admin_dong_over_several_legal_dongs_uses_midpoint():
    loc = resolve("청운효자동")

    assert loc.latitude == pytest.approx(37.59)
    assert loc.longitude == pytest.approx(126.97)
    assert loc.label == "종로구 청운효자동"


def test_admin_dong_only_in_gu():
    # 관악구에는 법정동 신사동이 없고 행정동 신사동만 있다 → 법정동 신림동
    loc = resolve("관악구 신사동")

    assert loc.label == "관악구 신사동"
    assert (loc.latitude, loc.longitude) == (37.48, 126.93)


# ---------- 찾지 못함 / 서울 밖 ----------


@pytest.mark.parametrize(
    "text", ["경기도 성남시 분당구", "판교 회사", "판교역", "인천 부평", "수원시"]
)
def test_outside_seoul(text):
    with pytest.raises(HousingAddressOutOfRangeError):
        resolve(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "테헤란로 152",  # 도로명만 있음
        "벽산아파트 정류장",  # 버스 정류장은 받지 않음
        "동탄역",  # 목록에 없는 서울 밖 역은 구분하지 못해 같은 안내로 간다
        "마포구 역삼동",  # 그 구에 없는 동
    ],
)
def test_not_found(text):
    with pytest.raises(HousingAddressNotFoundError) as e:
        resolve(text)

    # 구만 말하면 못 찾으므로 안내에 "구·동" 대신 "동 이름"과 예시를 쓴다
    assert "서울 지하철역이나 동 이름(예: 강남역, 역삼동)" in e.value.message


# ---------- DB 읽기 ----------


@pytest.fixture
async def conn():
    """실제 DB에 넣어 보고 끝나면 되돌린다."""
    engine = get_engine()
    async with engine.connect() as connection:
        trans = await connection.begin()
        try:
            yield connection
        finally:
            await trans.rollback()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_load_stations_averages_transfer_station(conn) -> None:
    # 합성 데이터: 노선이 다른 같은 이름의 역 두 개 + 버스 정류장 하나
    await conn.execute(
        TransitStop.__table__.insert(),
        [
            {"stop_id": "SUBWAY:T1", "mode": "SUBWAY", "stop_name": "테스트역사",
             "latitude": 37.0, "longitude": 127.0},
            {"stop_id": "SUBWAY:T2", "mode": "SUBWAY", "stop_name": "테스트역사",
             "latitude": 37.2, "longitude": 127.2},
            {"stop_id": "BUS:T3", "mode": "BUS", "stop_name": "테스트정류장",
             "latitude": 37.0, "longitude": 127.0},
        ],
    )  # fmt: skip

    stations = {s.name: s for s in await load_stations(conn)}

    assert stations["테스트역사"].latitude == pytest.approx(37.1)
    assert stations["테스트역사"].longitude == pytest.approx(127.1)
    assert "테스트정류장" not in stations  # 버스 정류장은 출발점으로 받지 않는다


@pytest.mark.db
@pytest.mark.anyio
async def test_load_dong_places_reads_admin_names(conn) -> None:
    await conn.execute(
        RegionDong.__table__.insert(),
        [
            {"bjd_code": "9999010100", "gu_code": "99990", "gu_name": "테스트구",
             "dong_name": "테스트동", "latitude": 37.5, "longitude": 127.0,
             "adm_names": ["테스트1동"], "is_active": False},
            {"bjd_code": "9999010200", "gu_code": "99990", "gu_name": "테스트구",
             "dong_name": "좌표없는동", "latitude": None, "longitude": None,
             "adm_names": [], "is_active": True},
        ],
    )  # fmt: skip

    ours = {d.bjd_code: d for d in await load_dong_places(conn) if d.bjd_code.startswith("9999")}

    assert set(ours) == {"9999010100"}  # 좌표가 없는 동은 출발점이 될 수 없어 뺀다
    assert ours["9999010100"].adm_names == ("테스트1동",)  # 거래가 없는 동도 직장 위치는 된다
