"""도로명주소 API로 주소를 검색하고, 공공 API 조회에 필요한 지번 정보를 추출한다.

(ai #82·#95, 담당: 화영)

화면이 search_addresses로 후보 목록을 받아 사용자가 고르고, 고른 결과를 extract_address_info로
공공 API 조회 값으로 바꾼다. get_address_info(첫 번째 결과)는 개발·확인용이다.
"""

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import status

from app.core.exceptions import ExternalAPIError, JipgeError
from app.domains.contract.config import get_contract_settings

logger = logging.getLogger(__name__)

ADDRESS_API_URL = "https://business.juso.go.kr/addrlink/addrLinkApi.do"
TIMEOUT_SEC = 10
MAX_ATTEMPTS = 2  # 첫 시도 + 1회 재시도 (NFR-035)
MAX_PAGE_SIZE = 100  # 도로명주소 API의 countPerPage 최대값

# 도로명주소 API 오류 코드 중 사용자 검색어 문제(도로명주소 API 오류 코드표 기준).
# 서버 장애가 아니라 다시 입력하면 되는 경우라 422로 돌려준다
KEYWORD_ERROR_CODES = {
    "E0005",  # 검색어 미입력
    "E0006",  # 주소를 상세히 입력
    "E0008",  # 한 글자 검색 불가
    "E0009",  # 문자·숫자를 같이 입력
    "E0010",  # 검색어가 너무 김
    "E0011",  # 검색어에 너무 긴 숫자 포함
    "E0012",  # 특수문자+숫자만으로 검색 불가
    "E0013",  # SQL 예약어·특수문자 검색 불가
    "E0015",  # 검색 범위 초과
}


class AddressAPIError(ExternalAPIError):
    """도로명주소 API 오류. 메시지는 사용자 응답에 나가므로 내부 정보는 로그에만 남긴다."""

    message = "주소 검색에 실패했습니다."


class AddressKeywordError(JipgeError):
    """검색어 문제로 주소를 검색할 수 없는 경우. 도로명주소 API의 안내 문구를 그대로 보여 준다."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "VALIDATION_ERROR"
    message = "검색어를 확인해 주세요."


@dataclass(frozen=True)
class AddressSearchResult:
    """주소 검색 결과 한 페이지"""

    items: list[dict[str, Any]]  # 도로명주소 API의 juso 항목 그대로
    total_count: int  # 전체 결과 수


@dataclass(frozen=True)
class AddressInfo:
    """공공 API 조회에 필요한 주소 정보"""

    adm_cd: str  # 법정동코드(10자리)
    sigungu_cd: str  # 시군구코드
    bjdong_cd: str  # 법정동코드
    mt_yn: str  # 산 여부(0: 대지, 1: 산). 건축물대장 platGbCd에 그대로 사용
    bun: str  # 지번 본번(4자리)
    ji: str  # 지번 부번(4자리)
    pnu: str  # 필지 고유번호: 법정동코드(10) + 필지구분(1) + 본번(4) + 부번(4)
    bd_mgt_sn: str | None  # 건물관리번호
    road_addr: str | None  # 도로명주소(표시용)
    bd_kdcd: str | None  # 공동주택 여부(1: 공동주택, 0: 비공동주택)


async def search_addresses(
    keyword: str,
    *,
    page: int = 1,
    size: int = 10,
    client: httpx.AsyncClient | None = None,
) -> AddressSearchResult:
    """주소를 검색해 후보 목록 한 페이지와 전체 결과 수를 돌려준다."""
    if page < 1:
        raise ValueError("page는 1 이상의 정수여야 합니다.")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise ValueError(f"size는 1 이상 {MAX_PAGE_SIZE} 이하의 정수여야 합니다.")

    api_key = get_contract_settings().addr_api_key
    if api_key is None:
        logger.error("CONTRACT_ADDR_API_KEY가 설정되지 않았습니다.")
        raise AddressAPIError()

    params = {
        "confmKey": api_key.get_secret_value(),
        "currentPage": page,
        "countPerPage": size,
        "keyword": keyword,
        "resultType": "json",
    }

    if client is None:
        async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as new_client:
            response = await _get_with_retry(new_client, params)
    else:
        response = await _get_with_retry(client, params)

    try:
        results = response.json()["results"]
        common = results["common"]
    except (ValueError, KeyError, TypeError):
        logger.warning("주소 검색 API 응답 구조가 예상과 다름")
        raise AddressAPIError() from None

    error_code = common.get("errorCode")
    if error_code in KEYWORD_ERROR_CODES:
        raise AddressKeywordError(common.get("errorMessage") or None)
    if error_code != "0":
        logger.warning("주소 검색 API 오류 [%s] %s", error_code, common.get("errorMessage"))
        raise AddressAPIError()

    try:
        total_count = int(common.get("totalCount") or 0)
    except (TypeError, ValueError):
        total_count = 0

    return AddressSearchResult(items=results.get("juso") or [], total_count=total_count)


async def get_address_info(
    user_address: str, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any] | None:
    """주소를 검색해 첫 번째 결과를 돌려준다. 결과가 없으면 None. (개발·확인용)"""
    result = await search_addresses(user_address, size=1, client=client)
    return result.items[0] if result.items else None


async def _get_with_retry(client: httpx.AsyncClient, params: dict[str, Any]) -> httpx.Response:
    """연결 실패·서버 오류는 1번 다시 시도한다.

    승인키가 URL에 들어가지만, 공통 로그 설정에서 httpx 요청 로그를 남기지 않는다(#98).
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await client.get(ADDRESS_API_URL, params=params, timeout=TIMEOUT_SEC)
        except httpx.TransportError as e:
            # 예외 메시지에는 인증키가 든 URL이 있으므로 예외 종류만 남긴다
            logger.warning("주소 검색 연결 실패(%s) %d/%d", type(e).__name__, attempt, MAX_ATTEMPTS)
            if attempt == MAX_ATTEMPTS:
                raise AddressAPIError() from None
            continue
        except httpx.RequestError as e:
            # 연결 오류가 아닌 요청 오류(응답 해석 실패, 리다이렉트 초과 등)는 다시 시도하지 않는다
            logger.warning("주소 검색 요청 실패(%s)", type(e).__name__)
            raise AddressAPIError() from None
        if response.status_code >= 500 and attempt < MAX_ATTEMPTS:
            logger.warning(
                "주소 검색 서버 오류 HTTP %d %d/%d", response.status_code, attempt, MAX_ATTEMPTS
            )
            continue
        if response.status_code >= 400:
            logger.warning("주소 검색 HTTP %d", response.status_code)
            raise AddressAPIError()
        return response
    raise AddressAPIError()  # 반복문 안에서 return 또는 raise 하므로 여기까지 오지 않는다


def extract_address_info(address_info: dict[str, Any]) -> AddressInfo:
    """주소 검색 결과에서 공공 API 조회에 필요한 정보를 추출한다."""
    adm_cd = address_info["admCd"]
    mt_yn = address_info["mtYn"]

    # 지번 본번, 부번은 4자리로 맞춘다
    bun = address_info["lnbrMnnm"].zfill(4)
    ji = address_info["lnbrSlno"].zfill(4)

    land_type = "2" if mt_yn == "1" else "1"  # 필지구분 (일반: 1, 산: 2)

    return AddressInfo(
        adm_cd=adm_cd,
        sigungu_cd=adm_cd[:5],
        bjdong_cd=adm_cd[5:],
        mt_yn=mt_yn,
        bun=bun,
        ji=ji,
        pnu=f"{adm_cd}{land_type}{bun}{ji}",
        bd_mgt_sn=address_info.get("bdMgtSn"),
        road_addr=address_info.get("roadAddr"),
        bd_kdcd=address_info.get("bdKdcd"),
    )
