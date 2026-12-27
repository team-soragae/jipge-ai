"""계약(위험분석) 공개 API. 화면이 부르는 API다. (담당: 화영)

경로는 API 명세처럼 리소스 이름만 쓴다(코드 컨벤션 5절 "리소스 중심 URL").
그래서 도메인 라우터(router.py, /contract 단독 실행용)와 달리 앞에 붙는 경로가 없다.
app/api/router.py에 등록한다.

- GET /addresses   주소 검색 후보 목록 (ai #95)
- /documents/...   등기부 업로드·조회·취소·분석 진행 (document/router.py, ai #61)
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.domains.contract import service
from app.domains.contract.building.address_api import MAX_PAGE_SIZE
from app.domains.contract.document.crypto import require_key_in_prod
from app.domains.contract.document.router import router as document_router
from app.domains.contract.member import require_member
from app.domains.contract.schemas import AddressSearchResponse

# 운영에서 등기부 암호화 키가 없으면 앱이 시작되지 않게 한다(설계서 11.1절)
require_key_in_prod()

router = APIRouter(tags=["contract"])
router.include_router(document_router)


@router.get("/addresses", response_model=AddressSearchResponse, summary="위험분석 주소 검색")
async def search_addresses(
    request: Request,
    keyword: Annotated[str, Query(min_length=2, max_length=80, description="검색할 주소")],
    page: Annotated[int, Query(ge=1, description="페이지 번호")] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE, description="한 페이지 결과 수")] = 10,
) -> AddressSearchResponse:
    """도로명주소 API를 대신 호출해 주소 후보 목록을 돌려준다. (ai #95)

    사용자가 고른 후보의 코드 값(admCd·mtYn·bun·ji)을 업로드 요청에 함께 보낸다.
    회원 전용이다. 팀 공용 주소 검색 키의 하루 호출 한도를 비회원이 쓰지 못하게 한다.
    """
    await require_member(request)
    return await service.search_address_candidates(keyword, page=page, size=size)
