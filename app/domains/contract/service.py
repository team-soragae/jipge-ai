"""계약 서류 OCR · 위험 분석 비즈니스 로직. (담당: 화영)

`async def 함수명(req: 입력모델) -> 출력모델` 형태로 작성합니다. (app/tools/base.py 참고)
"""

import logging
from typing import Any

from app.domains.contract.building.address_api import extract_address_info, search_addresses
from app.domains.contract.schemas import AddressCandidate, AddressSearchResponse

logger = logging.getLogger(__name__)


async def search_address_candidates(keyword: str, *, page: int, size: int) -> AddressSearchResponse:
    """주소를 검색해 화면에 보여 줄 후보 목록으로 바꾼다. (ai #95)"""

    result = await search_addresses(keyword, page=page, size=size)
    items: list[AddressCandidate] = []

    for item in result.items:
        try:
            items.append(_to_candidate(item))
        except (KeyError, TypeError, AttributeError):
            # 코드 값이 빠진 항목은 고를 수 없으므로 건너뛴다(주소 내용은 로그에 남기지 않음)
            logger.warning("주소 검색 결과에 필요한 값이 없어 후보에서 제외")

    return AddressSearchResponse(items=items, total_count=result.total_count, page=page)


def _to_candidate(item: dict[str, Any]) -> AddressCandidate:
    """도로명주소 API 결과 하나를 후보로 바꾼다.

    코드 값은 건축물대장 조회 형식(번·지 4자리)으로 맞춘다.
    """
    info = extract_address_info(item)
    return AddressCandidate(
        road_address=item.get("roadAddr") or "",
        jibun_address=item.get("jibunAddr") or "",
        building_name=item.get("bdNm") or "",
        zip_code=item.get("zipNo") or "",
        adm_cd=info.adm_cd,
        mt_yn=info.mt_yn,
        bun=info.bun,
        ji=info.ji,
    )
