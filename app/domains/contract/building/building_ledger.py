"""건축물대장(국토교통부 건축HUB) API 조회. (ai #83, 담당: 화영)

주소 검색 결과(AddressInfo)의 시군구·법정동코드, 번·지로 건축물대장 오퍼레이션을 호출하고
모든 페이지의 item을 모아 돌려준다.
"""

import logging
from typing import Any
from urllib.parse import unquote

import httpx

from app.core.exceptions import ExternalAPIError
from app.domains.contract.building.address_api import AddressInfo
from app.domains.contract.config import get_contract_settings

logger = logging.getLogger(__name__)

BASE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService"
TIMEOUT_SEC = 10
MAX_ATTEMPTS = 2  # 첫 시도 + 1회 재시도 (NFR-035)
DEFAULT_ROWS = 100

# 조회 항목 키 -> 오퍼레이션 경로
BUILDING_OPERATIONS = {
    "title": "getBrTitleInfo",  # 표제부
    "basis": "getBrBasisOulnInfo",  # 기본개요
    "floor": "getBrFlrOulnInfo",  # 층별개요
    "expos_pubuse_area": "getBrExposPubuseAreaInfo",  # 전유공용면적
    "house_price": "getBrHsprcInfo",  # 주택가격
    "expos": "getBrExposInfo",  # 전유부
    "wclf": "getBrWclfInfo",  # 오수정화시설
    "recap_title": "getBrRecapTitleInfo",  # 총괄표제부
    "atch_jibun": "getBrAtchJibunInfo",  # 부속지번
    "jijigu": "getBrJijiguInfo",  # 지역지구구역
}


class BuildingLedgerAPIError(ExternalAPIError):
    """건축물대장 API 조회 실패.

    message와 detail은 공통 오류 처리기가 사용자 응답에 그대로 담으므로 내부 정보를 넣지 않는다.
    원인(결과 코드, HTTP 상태 등)은 cause에 따로 담아 로그·디버깅에만 쓴다.
    """

    message = "건축물대장 조회에 실패했습니다."

    def __init__(self, cause: str | None = None) -> None:
        super().__init__()
        self.cause = cause


class IncompleteResultError(BuildingLedgerAPIError):
    """전체 데이터를 다 받지 못한 경우. API 호출 횟수 제한 때문에 페이지 상한을 둔다."""

    def __init__(self, operation_key: str, total_count: int, items: list[dict[str, Any]]) -> None:
        self.operation_key = operation_key
        self.total_count = total_count
        self.items = items
        super().__init__(
            f"전체 데이터를 다 받지 못했습니다({operation_key}): "
            f"전체 {total_count}건 중 {len(items)}건 조회"
        )


def error_detail(error: BuildingLedgerAPIError) -> str:
    """디버깅용 오류 설명. cause가 없으면 message."""
    return str(error.cause or error.message)


def _get_service_key() -> str:
    key = get_contract_settings().data_go_kr_api_key
    if key is None:
        logger.error("CONTRACT_DATA_GO_KR_API_KEY가 설정되지 않았습니다.")
        raise BuildingLedgerAPIError("CONTRACT_DATA_GO_KR_API_KEY 없음")
    # Encoding 키를 넣었을 때 이중 인코딩되지 않도록 한 번 디코딩한다(Decoding 키는 그대로)
    return unquote(key.get_secret_value())


def _build_base_params(address: AddressInfo) -> dict[str, str]:
    """모든 오퍼레이션에 공통으로 들어가는 주소 파라미터"""
    return {
        "sigunguCd": address.sigungu_cd,
        "bjdongCd": address.bjdong_cd,
        "platGbCd": address.mt_yn,  # 0: 대지, 1: 산, 2: 블록
        "bun": address.bun,
        "ji": address.ji,
    }


def parse_items(data: Any) -> tuple[list[dict[str, Any]], int]:
    """응답 JSON에서 item 목록과 전체 건수를 꺼낸다."""
    if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
        raise BuildingLedgerAPIError(f"예상과 다른 응답 구조: {str(data)[:300]}")

    response = data["response"]
    header = response.get("header") or {}

    result_code = header.get("resultCode")
    if result_code != "00":
        raise BuildingLedgerAPIError(f"[{result_code}] {header.get('resultMsg')}")

    body = response.get("body") or {}
    if not isinstance(body, dict):
        raise BuildingLedgerAPIError(f"예상과 다른 body 구조: {str(body)[:300]}")

    try:
        total_count = int(body.get("totalCount") or 0)
    except (TypeError, ValueError):
        raise BuildingLedgerAPIError(
            f"totalCount 값이 숫자가 아님: {body.get('totalCount')!r}"
        ) from None

    items = body.get("items")

    if not items:
        return [], total_count
    if not isinstance(items, dict):
        raise BuildingLedgerAPIError(f"예상과 다른 items 구조: {str(items)[:300]}")

    item = items.get("item") or []
    if isinstance(item, dict):
        item = [item]
    if not isinstance(item, list):
        raise BuildingLedgerAPIError(f"예상과 다른 item 구조: {str(item)[:300]}")

    return item, total_count


async def _get_with_retry(
    client: httpx.AsyncClient, url: str, params: dict[str, Any], operation_key: str
) -> httpx.Response:
    """연결 실패·서버 오류는 1번 다시 시도한다.

    공공데이터포털은 GET만 받아 serviceKey가 URL에 들어간다. 예외 메시지에는 URL이 있으므로
    예외 종류만 남긴다.
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await client.get(url, params=params, timeout=TIMEOUT_SEC)
        except httpx.TransportError as e:
            logger.warning(
                "건축물대장 연결 실패 %s(%s) %d/%d",
                operation_key,
                type(e).__name__,
                attempt,
                MAX_ATTEMPTS,
            )
            if attempt == MAX_ATTEMPTS:
                raise BuildingLedgerAPIError(
                    f"요청 실패({operation_key}): {type(e).__name__}"
                ) from None
            continue
        except httpx.RequestError as e:
            # 연결 오류가 아닌 요청 오류(응답 해석 실패, 리다이렉트 초과 등)는 다시 시도하지 않는다
            raise BuildingLedgerAPIError(
                f"요청 실패({operation_key}): {type(e).__name__}"
            ) from None
        if response.status_code >= 500 and attempt < MAX_ATTEMPTS:
            logger.warning(
                "건축물대장 서버 오류 %s HTTP %d %d/%d",
                operation_key,
                response.status_code,
                attempt,
                MAX_ATTEMPTS,
            )
            continue
        if response.status_code >= 400:
            raise BuildingLedgerAPIError(f"HTTP {response.status_code} 오류({operation_key})")
        return response
    raise BuildingLedgerAPIError(f"요청 실패({operation_key})")  # 반복문 안에서 끝난다


async def fetch_building_ledger(
    operation_key: str,
    address: AddressInfo,
    *,
    extra_params: dict[str, str | None] | None = None,
    num_of_rows: int = DEFAULT_ROWS,
    max_pages: int | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """건축물대장 오퍼레이션 하나를 호출하고 모든 페이지의 item을 list로 돌려준다.

    extra_params: 동/호명 등 오퍼레이션별 추가 파라미터. None, 빈 문자열인 값은 보내지 않는다.
    """
    if operation_key not in BUILDING_OPERATIONS:
        raise ValueError(f"알 수 없는 오퍼레이션: {operation_key}")
    if num_of_rows < 1:
        raise ValueError("num_of_rows는 1 이상의 정수여야 합니다.")
    if max_pages is not None and max_pages < 1:
        raise ValueError("max_pages는 1 이상의 정수여야 합니다.")

    if client is None:
        async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as new_client:
            return await _fetch_all_pages(
                new_client, operation_key, address, extra_params, num_of_rows, max_pages
            )
    return await _fetch_all_pages(
        client, operation_key, address, extra_params, num_of_rows, max_pages
    )


async def _fetch_all_pages(
    client: httpx.AsyncClient,
    operation_key: str,
    address: AddressInfo,
    extra_params: dict[str, str | None] | None,
    num_of_rows: int,
    max_pages: int | None,
) -> list[dict[str, Any]]:
    url = f"{BASE_URL}/{BUILDING_OPERATIONS[operation_key]}"
    params: dict[str, Any] = {
        "serviceKey": _get_service_key(),
        **_build_base_params(address),
        "numOfRows": num_of_rows,
        "_type": "json",
    }
    if extra_params:
        params.update({k: v for k, v in extra_params.items() if v is not None and v != ""})

    all_items: list[dict[str, Any]] = []
    page_no = 1

    while True:
        params["pageNo"] = page_no
        response = await _get_with_retry(client, url, params, operation_key)

        # 인증키 오류 등은 _type=json이어도 XML로 오는 경우가 있다
        try:
            data = response.json()
        except ValueError:
            raise BuildingLedgerAPIError(
                f"JSON이 아닌 응답({operation_key}): {response.text[:300]}"
            ) from None

        items, total_count = parse_items(data)
        all_items.extend(items)

        if len(all_items) >= total_count:
            return all_items

        # 아직 전체를 받지 않았는데 빈 목록이 왔거나, 페이지 상한에 도달한 경우
        if not items or (max_pages is not None and page_no >= max_pages):
            raise IncompleteResultError(operation_key, total_count, all_items)

        page_no += 1
