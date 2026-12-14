"""Health Check API. 배포 환경의 Liveness/Readiness 확인에 사용합니다."""

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings
from app.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(app=settings.app_name, env=settings.app_env)
