"""도로명주소 API로 주소를 검색하고, 공공 API 조회에 필요한 지번 정보를 추출한다.

(ai #82, 담당: 화영)

개발용으로 검색 결과의 첫 번째 주소를 사용한다.
나중에 화면에서 사용자가 주소를 고르게 되면, 그 결과를 extract_address_info에 바로 넘겨 사용한다.
"""

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.exceptions import ExternalAPIError
from app.domains.contract.config import get_contract_settings

logger = logging.getLogger(__name__)

ADDRESS_API_URL = "https://business.juso.go.kr/addrlink/addrLinkApi.do"
TIMEOUT_SEC = 10
MAX_ATTEMPTS = 2  # 첫 시도 + 1회 재시도 (NFR-035)


class AddressAPIError(ExternalAPIError):
    """도로명주소 API 오류. 메시지는 사용자 응답에 나가므로 내부 정보는 로그에만 남긴다."""

    message = "주소 검색에 실패했습니다."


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


async def get_address_info(
    user_address: str, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any] | None:
    """주소를 검색해 첫 번째 결과를 돌려준다. 결과가 없으면 None."""

    api_key = get_contract_settings().addr_api_key
    if api_key is None:
        logger.error("CONTRACT_ADDR_API_KEY가 설정되지 않았습니다.")
        raise AddressAPIError()

    params = {
        "confmKey": api_key.get_secret_value(),
        "currentPage": 1,
        "countPerPage": 10,
        "keyword": user_address,
        "resultType": "json",
    }

    if client is None:
        async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as new_client:
            response = await _post_with_retry(new_client, params)
    else:
        response = await _post_with_retry(client, params)

    results = response.json()["results"]

    common = results["common"]
    if common["errorCode"] != "0":
        logger.warning("주소 검색 API 오류 [%s] %s", common["errorCode"], common["errorMessage"])
        raise AddressAPIError()

    addresses = results["juso"] or []
    return addresses[0] if addresses else None


async def _post_with_retry(client: httpx.AsyncClient, form: dict[str, Any]) -> httpx.Response:
    """연결 실패·서버 오류는 1번 다시 시도한다.

    승인키가 URL에 남지 않도록 POST 본문으로 보낸다(httpx 요청 로그에는 URL이 기록된다).
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await client.post(ADDRESS_API_URL, data=form, timeout=TIMEOUT_SEC)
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
