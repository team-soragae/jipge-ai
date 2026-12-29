"""지역 추천 단독 실행 API. (담당: 혜빈)

Agent를 거치지 않고 도메인 기능을 직접 호출·검증하기 위한 엔드포인트입니다.
개발 확인용이라 운영(APP_ENV=prod)에서는 app/api/router.py가 404로 막습니다(ai #133).
"""

from fastapi import APIRouter

from app.domains.housing.schemas import HousingRecommendRequest, HousingRecommendResult
from app.domains.housing.tools import housing_recommend_regions

router = APIRouter(prefix="/housing", tags=["housing"])


@router.post("/recommend", response_model=HousingRecommendResult)
async def recommend(req: HousingRecommendRequest) -> HousingRecommendResult:
    """추천 Tool과 똑같이 계산한다. /docs에서 진짜 데이터로 결과를 확인할 때 쓴다 (ai #41)."""
    return await housing_recommend_regions(req)
