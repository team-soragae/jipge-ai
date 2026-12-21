"""계약 서류 OCR · 위험 분석 단독 실행 API. (담당: 화영)

Agent를 거치지 않고 도메인 기능을 직접 호출·검증하기 위한 엔드포인트입니다.
운영 환경 노출 여부는 팀 합의 후 결정합니다.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.domains.contract import service
from app.domains.contract.building.address_api import MAX_PAGE_SIZE
from app.domains.contract.schemas import AddressSearchResponse

router = APIRouter(prefix="/contract", tags=["contract"])


@router.get("/addresses", response_model=AddressSearchResponse, summary="위험분석 주소 검색")
async def search_addresses(
    keyword: Annotated[str, Query(min_length=2, max_length=80, description="검색할 주소")],
    page: Annotated[int, Query(ge=1, description="페이지 번호")] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE, description="한 페이지 결과 수")] = 10,
) -> AddressSearchResponse:
    """도로명주소 API를 대신 호출해 주소 후보 목록을 돌려준다. (ai #95)

    사용자가 고른 후보의 코드 값(admCd·mtYn·bun·ji)을 업로드 요청에 함께 보낸다.
    """
    # TODO: 위험분석은 회원 전용. FastAPI 인증 방식이 정해지면 회원 확인을 붙인다
    return await service.search_address_candidates(keyword, page=page, size=size)
