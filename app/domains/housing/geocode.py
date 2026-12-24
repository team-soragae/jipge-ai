"""직장 주소 → 좌표(위도·경도). (ai #41, 담당: 혜빈)

통근 시간(commute.py)은 좌표로 계산하므로 사용자가 말한 직장 주소를 먼저 좌표로 바꾼다.
카카오 로컬 API를 쓴다(12/24 혜빈 결정). 키는 HOUSING_KAKAO_REST_API_KEY.

찾는 순서
1. 주소 검색: "서울 중구 세종대로 110"처럼 주소로 말한 경우
2. 키워드 검색: 주소로 못 찾으면 "강남역", "OO타워"처럼 장소 이름으로 다시 찾는다
   (대화에서는 주소 대신 회사·역 이름을 말하는 경우가 많다)
둘 다 없으면 HOUSING_ADDRESS_NOT_FOUND, 서울이 아니면 HOUSING_ADDRESS_OUT_OF_RANGE (Tool 명세 10절).

개인정보: 주소 원문은 로그에 남기지 않는다(Tool 명세 11절). 좌표 원본도 저장하지 않는다.
키는 URL이 아니라 Authorization 헤더로 보내서 오류 메시지에 섞이지 않는다.
"""

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import status

from app.core.exceptions import ExternalAPIError, JipgeError
from app.domains.housing.config import get_housing_settings

logger = logging.getLogger(__name__)

ADDRESS_URL = "https://dapi.kakao.com/v2/local/search/address.json"
KEYWORD_URL = "https://dapi.kakao.com/v2/local/search/keyword.json"
TIMEOUT_SEC = 5
MAX_ATTEMPTS = 2  # 첫 시도 + 1회 재시도 (Tool 명세 10절 EXTERNAL_API_ERROR 1회)
SEOUL_PREFIX = "서울"  # 카카오 결과의 시·도 이름. "서울" 또는 "서울특별시"


class HousingAddressNotFoundError(JipgeError):
    """주소·장소로 찾지 못함. 사용자가 다시 말하면 되는 경우라 422."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "HOUSING_ADDRESS_NOT_FOUND"
    message = "직장 위치를 찾지 못했어요. 도로명 주소나 건물 이름으로 다시 알려 주세요."


class HousingAddressOutOfRangeError(JipgeError):
    """서울 밖 직장. 추천 대상이 서울 법정동이라 통근을 계산할 수 없다(D-10)."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "HOUSING_ADDRESS_OUT_OF_RANGE"
    message = "지금은 서울에 있는 직장만 동네를 추천할 수 있어요."


class KakaoLocalError(ExternalAPIError):
    """카카오 API 장애·키 오류. 자세한 이유는 로그에만 남긴다."""

    message = "직장 위치를 확인하지 못했어요. 잠시 뒤 다시 시도해 주세요."


@dataclass(frozen=True)
class WorkLocation:
    latitude: float
    longitude: float
    sido: str  # 시·도 이름. 서울인지 확인하는 데만 쓴다


def _sido_of(document: dict[str, Any]) -> str:
    """검색 결과 한 건의 시·도 이름.

    주소 검색: address(지번) 또는 road_address(도로명) 안의 region_1depth_name
    키워드 검색: address_name("서울 강남구 역삼동 …")의 첫 단어
    """
    for key in ("road_address", "address"):
        part = document.get(key)
        if isinstance(part, dict) and part.get("region_1depth_name"):
            return part["region_1depth_name"]
    return (document.get("address_name") or "").split(" ")[0]


def to_location(document: dict[str, Any]) -> WorkLocation:
    """카카오 결과 한 건 → WorkLocation. 카카오는 x가 경도, y가 위도다."""
    try:
        return WorkLocation(float(document["y"]), float(document["x"]), _sido_of(document))
    except (KeyError, TypeError, ValueError):
        logger.warning("카카오 로컬 응답 구조가 예상과 다름")
        raise KakaoLocalError() from None


async def _get_with_retry(
    client: httpx.AsyncClient, url: str, query: str, api_key: str
) -> list[dict[str, Any]]:
    """검색 결과 documents. 연결 실패·서버 오류는 1번 다시 시도한다."""
    headers = {"Authorization": f"KakaoAK {api_key}"}
    params = {"query": query, "size": 1}  # 가장 잘 맞는 1건만 쓴다
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await client.get(url, params=params, headers=headers, timeout=TIMEOUT_SEC)
        except httpx.TransportError as e:
            # 예외 메시지에 검색어(주소)가 든 URL이 있어서 예외 종류만 남긴다
            logger.warning(
                "카카오 로컬 연결 실패(%s) %d/%d", type(e).__name__, attempt, MAX_ATTEMPTS
            )
            if attempt == MAX_ATTEMPTS:
                raise KakaoLocalError() from None
            continue
        if response.status_code >= 500 and attempt < MAX_ATTEMPTS:
            logger.warning("카카오 로컬 서버 오류 HTTP %d", response.status_code)
            continue
        if response.status_code >= 400:
            # 401·403이면 키가 틀렸거나 카카오 개발자 콘솔에서 로컬 API가 꺼져 있다
            logger.warning("카카오 로컬 HTTP %d", response.status_code)
            raise KakaoLocalError()
        try:
            return response.json()["documents"]
        except (ValueError, KeyError, TypeError):
            logger.warning("카카오 로컬 응답 구조가 예상과 다름")
            raise KakaoLocalError() from None
    raise KakaoLocalError()  # 반복문 안에서 return 또는 raise 하므로 여기까지 오지 않는다


async def geocode_work_address(
    address: str, *, client: httpx.AsyncClient | None = None
) -> WorkLocation:
    """직장 주소(또는 장소 이름)를 서울 안의 좌표로 바꾼다.

    client: 테스트에서 가짜 응답을 넣을 때 쓴다. 없으면 여기서 만들고 닫는다.
    """
    query = address.strip()
    if not query:
        raise HousingAddressNotFoundError()

    api_key = get_housing_settings().kakao_rest_api_key
    if api_key is None:
        logger.error("HOUSING_KAKAO_REST_API_KEY가 설정되지 않았습니다.")
        raise KakaoLocalError()
    key = api_key.get_secret_value()

    async def search(c: httpx.AsyncClient) -> WorkLocation:
        documents = await _get_with_retry(c, ADDRESS_URL, query, key)  # 1. 주소로
        if not documents:
            documents = await _get_with_retry(c, KEYWORD_URL, query, key)  # 2. 장소 이름으로
        if not documents:
            raise HousingAddressNotFoundError()
        return to_location(documents[0])

    if client is None:
        async with httpx.AsyncClient() as new_client:
            location = await search(new_client)
    else:
        location = await search(client)

    if not location.sido.startswith(SEOUL_PREFIX):
        raise HousingAddressOutOfRangeError()
    return location
