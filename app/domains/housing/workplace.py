"""직장 위치 → 좌표(위도·경도). (ai #41, 담당: 혜빈)

통근 시간(commute.py)은 좌표로 계산하므로, 사용자가 말한 직장 위치를 먼저 좌표로 바꾼다.
외부 API(카카오 등)는 쓰지 않고 우리 DB의 지하철역·법정동만으로 찾는다(12/27 혜빈 결정).
- 카카오 로컬 API는 결과를 가공해 저장하면 안 되는데, 추천 결과는 저장되므로 쓰지 않는다
- 사람들은 회사 상세 주소보다 "강남역", "역삼동"처럼 말하는 경우가 많다
- 추천 결과가 동 단위라 직장 위치가 몇백 m 틀려도 결과는 거의 같다

찾는 순서 (입력을 띄어쓰기로 나눈 낱말마다 본다)
1. 서울 밖 지역 이름("경기", "성남시", "판교역" 등)이 있으면 → HOUSING_ADDRESS_OUT_OF_RANGE
2. 구 이름("강남구")이 있으면 기억해 두고, 동은 그 구 안에서만 찾는다
3. 지하철역: "강남역", "강남" → 역 위치 (환승역은 노선별 위치의 평균)
4. 동: 법정동 이름 → 없으면 행정동 이름("역삼1동", "서원동") → 동 중심
   3·4 순서: 구가 없으면 역 먼저("목동" → 목동역), 구가 있으면 동 먼저("양천구 목동" → 목동).
   역과 동 이름이 같은 곳(목동, 창동, 길동 등 14곳)에서 구를 붙여 말하면 동네를 뜻한다고 본다(12/27)
   - 이름이 여러 구에 있으면(신사동, 신정동) → HOUSING_ADDRESS_AMBIGUOUS + 후보
   - 행정동이 법정동 여러 개에 걸치면(청운효자동) → 그 법정동 중심들의 가운데
5. 아무것도 못 찾으면 → HOUSING_ADDRESS_NOT_FOUND
   버스 정류장 이름은 받지 않는다(이름이 많이 겹친다). 이때도 5번 안내로 역·동을 다시 묻는다.

개인정보: 사용자가 말한 원문은 로그에 남기지 않는다(Tool 명세 11절).
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.exceptions import JipgeError
from app.domains.housing.models import RegionDong, TransitMode, TransitStop

# 서울을 뜻하는 낱말. 있어도 그냥 넘어간다
SEOUL_WORDS = frozenset({"서울", "서울시", "서울특별시"})

# 서울 밖 지역 이름. 낱말이 이 중 하나와 똑같으면 서울 밖으로 본다(제가 정한 목록, 12/27).
# 17개 시·도와 서울로 출퇴근이 많은 경기·인천 시 이름 정도만 둔다.
# "판교역"처럼 끝의 "역"을 뗀 이름도 본다. 목록에 없는 곳("동탄역")은 NOT_FOUND 안내로 간다.
_OUTSIDE_BASE = (
    "경기", "인천", "부산", "대구", "광주", "대전", "울산", "세종", "강원", "충북", "충남",
    "전북", "전남", "경북", "경남", "제주",
    "수원", "성남", "고양", "용인", "부천", "안산", "안양", "남양주", "화성", "평택",
    "의정부", "시흥", "파주", "김포", "광명", "하남", "구리", "군포", "오산", "이천",
    "양주", "과천", "의왕", "판교", "분당", "일산",
)  # fmt: skip
_OUTSIDE_FULL = (
    "경기도", "인천광역시", "부산광역시", "대구광역시", "광주광역시", "대전광역시", "울산광역시",
    "세종특별자치시", "강원도", "강원특별자치도", "충청북도", "충청남도", "전라북도",
    "전북특별자치도", "전라남도", "경상북도", "경상남도", "제주도", "제주특별자치도",
)  # fmt: skip
OUTSIDE_SEOUL_WORDS = frozenset(
    {*_OUTSIDE_BASE, *(f"{w}시" for w in _OUTSIDE_BASE), *_OUTSIDE_FULL}
)

# 낱말을 나누는 기호: 띄어쓰기, 쉼표, 괄호
_SPLIT = re.compile(r"[\s,()]+")


class HousingAddressNotFoundError(JipgeError):
    """역·동으로 찾지 못함. 사용자가 다시 말하면 되는 경우라 422."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "HOUSING_ADDRESS_NOT_FOUND"
    message = (
        "직장 위치를 찾지 못했어요. 서울 지하철역이나 동 이름(예: 강남역, 역삼동)으로 알려 주세요. "
        "지금은 서울에 있는 직장만 동네를 추천할 수 있어요."
    )


class HousingAddressOutOfRangeError(JipgeError):
    """서울 밖 직장. 추천 대상이 서울 법정동이라 통근을 계산할 수 없다(D-10)."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "HOUSING_ADDRESS_OUT_OF_RANGE"
    message = "지금은 서울에 있는 직장만 동네를 추천할 수 있어요."


class HousingAddressAmbiguousError(JipgeError):
    """같은 이름의 동이 여러 구에 있음. detail.candidates에 "강남구 신사동" 같은 후보를 담는다.

    Agent는 후보를 보여 주고 어느 구인지 물은 뒤, "강남구 신사동"처럼 구를 붙여 다시 부른다.
    """

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "HOUSING_ADDRESS_AMBIGUOUS"
    message = "같은 이름의 동이 여러 구에 있어요. 어느 구인지 알려 주세요."


class WorkPlaceKind(StrEnum):
    STATION = "STATION"  # 지하철역 위치에서 출발
    DONG = "DONG"  # 동 중심에서 출발


@dataclass(frozen=True)
class Station:
    """지하철역 하나. 환승역은 노선별 위치를 평균 내 한 곳으로 본다."""

    name: str  # DB 이름 그대로. 보통 "역"이 빠져 있다("강남"), "서울역"은 원래 이름
    latitude: float
    longitude: float


@dataclass(frozen=True)
class DongPlace:
    """법정동 하나와 그 동에 걸친 행정동 이름들."""

    bjd_code: str
    gu_name: str
    dong_name: str
    latitude: float
    longitude: float
    adm_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class WorkLocation:
    """통근 계산의 출발점. label은 결과에 "강남역 기준"처럼 보여 줄 이름이다."""

    latitude: float
    longitude: float
    kind: WorkPlaceKind
    label: str


def _words(text: str) -> list[str]:
    return [w for w in _SPLIT.split(text.strip()) if w]


def _station_names(word: str) -> list[str]:
    """낱말로 찾아볼 역 이름 후보. "강남역" → ["강남역", "강남"], "강남" → ["강남"]."""
    if word.endswith("역") and len(word) > 1:
        return [word, word[:-1]]
    return [word]


def _midpoint(dongs: list[DongPlace]) -> tuple[float, float]:
    lat = sum(d.latitude for d in dongs) / len(dongs)
    lng = sum(d.longitude for d in dongs) / len(dongs)
    return lat, lng


def _find_dong(word: str, gu: str | None, dongs: list[DongPlace]) -> WorkLocation | None:
    """동 이름 하나로 찾는다. 법정동 이름 → 행정동 이름 순서."""
    in_gu = [d for d in dongs if gu is None or d.gu_name == gu]

    # 1) 법정동 이름과 똑같으면 그 동
    exact = [d for d in in_gu if d.dong_name == word]
    if len(exact) > 1:
        # 같은 이름의 행정동이 있는 구도 후보에 넣는다(신사동: 강남·은평 법정동 + 관악 행정동).
        # 법정동이 하나뿐이면 그 동으로 본다(삼성동 → 강남구. 관악구 삼성동은 구를 붙여 말한다)
        gus = {d.gu_name for d in exact} | {d.gu_name for d in in_gu if word in d.adm_names}
        candidates = [f"{g} {word}" for g in sorted(gus)]
        raise HousingAddressAmbiguousError(detail={"candidates": candidates})
    if exact:
        d = exact[0]
        return WorkLocation(
            d.latitude, d.longitude, WorkPlaceKind.DONG, f"{d.gu_name} {d.dong_name}"
        )

    # 2) 행정동 이름이면 그 행정동이 걸친 법정동들
    by_gu: dict[str, list[DongPlace]] = defaultdict(list)
    for d in in_gu:
        if word in d.adm_names:
            by_gu[d.gu_name].append(d)
    if len(by_gu) > 1:  # 행정동 이름도 여러 구에 있을 수 있다(신사동: 강남구·관악구)
        raise HousingAddressAmbiguousError(
            detail={"candidates": [f"{g} {word}" for g in sorted(by_gu)]}
        )
    if by_gu:
        [(gu_name, parts)] = by_gu.items()
        # 법정동 하나면 그 중심, 여러 개면 중심들의 가운데(제가 정한 부분, 12/27 확인)
        lat, lng = _midpoint(parts)
        return WorkLocation(lat, lng, WorkPlaceKind.DONG, f"{gu_name} {word}")
    return None


def resolve_workplace(text: str, stations: list[Station], dongs: list[DongPlace]) -> WorkLocation:
    """사용자가 말한 직장 위치를 출발점 좌표로 바꾼다. DB는 부르지 않는다(테스트하기 쉽게).

    Raises:
        HousingAddressOutOfRangeError: 서울 밖 지역 이름이 있음
        HousingAddressAmbiguousError: 같은 이름의 동이 여러 구에 있음
        HousingAddressNotFoundError: 역·동으로 찾지 못함
    """
    words = [w for w in _words(text) if w not in SEOUL_WORDS]
    if any(name in OUTSIDE_SEOUL_WORDS for w in words for name in _station_names(w)):
        raise HousingAddressOutOfRangeError

    gu_names = {d.gu_name for d in dongs}
    gu = next((w for w in words if w in gu_names), None)
    rest = [w for w in words if w != gu]

    def find_station() -> WorkLocation | None:
        # 구를 같이 말해도 그 구 안의 역인지는 따지지 않는다(역은 서울 안에서 이름이 겹치지 않는다)
        station_by_name = {s.name: s for s in stations}
        for word in rest:
            for name in _station_names(word):
                if name in station_by_name:
                    s = station_by_name[name]
                    label = name if name.endswith("역") else f"{name}역"
                    return WorkLocation(s.latitude, s.longitude, WorkPlaceKind.STATION, label)
        return None

    def find_dong() -> WorkLocation | None:
        for word in rest:
            found = _find_dong(word, gu, dongs)
            if found is not None:
                return found
        return None

    # 구가 없으면 역 먼저(역 위치가 동 중심보다 정확하다), 구가 있으면 동 먼저
    order = (find_dong, find_station) if gu else (find_station, find_dong)
    for find in order:
        found = find()
        if found is not None:
            return found
    raise HousingAddressNotFoundError


async def load_stations(conn: AsyncConnection) -> list[Station]:
    """지하철역을 이름별로 묶어 읽는다. 환승역은 노선별 위치의 평균."""
    stmt = (
        select(
            TransitStop.stop_name,
            func.avg(TransitStop.latitude),
            func.avg(TransitStop.longitude),
        )
        .where(TransitStop.mode == TransitMode.SUBWAY)
        .group_by(TransitStop.stop_name)
    )
    rows = (await conn.execute(stmt)).all()
    return [Station(name, float(lat), float(lng)) for name, lat, lng in rows]


async def load_dong_places(conn: AsyncConnection) -> list[DongPlace]:
    """법정동을 모두 읽는다. 좌표가 없는 동만 뺀다.

    거래가 없어 추천에서 빠진 동(is_active=false)도 직장 위치는 될 수 있어서 같이 읽는다.
    """
    stmt = select(
        RegionDong.bjd_code,
        RegionDong.gu_name,
        RegionDong.dong_name,
        RegionDong.latitude,
        RegionDong.longitude,
        RegionDong.adm_names,
    ).where(RegionDong.latitude.is_not(None), RegionDong.longitude.is_not(None))
    rows = (await conn.execute(stmt)).all()
    return [
        DongPlace(code, gu, dong, float(lat), float(lng), tuple(adm or ()))
        for code, gu, dong, lat, lng, adm in rows
    ]


async def find_workplace(conn: AsyncConnection, text: str) -> WorkLocation:
    """DB에서 역·동을 읽어 직장 위치를 찾는다. 서비스(service.py)가 부른다."""
    return resolve_workplace(text, await load_stations(conn), await load_dong_places(conn))
