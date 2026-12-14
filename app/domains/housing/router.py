"""주거 유형 비교 · 지역 추천 · 주거비 계산 단독 실행 API. (담당: 혜빈)

Agent를 거치지 않고 도메인 기능을 직접 호출·검증하기 위한 엔드포인트입니다.
운영 환경 노출 여부는 팀 합의 후 결정합니다.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/housing", tags=["housing"])
