"""Health Check API.

- GET /health       : Liveness. 프로세스가 살아 있는지만 확인합니다. (외부 의존성 확인 없음)
- GET /health/ready : Readiness. DB 연결까지 확인합니다.
"""

import logging

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.db.session import get_engine
from app.schemas.common import HealthResponse, ReadinessResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(app=settings.app_name, env=settings.app_env)


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness() -> JSONResponse:
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception as exc:  # 연결 실패 원인은 로그에만 남기고 응답에는 노출하지 않음
        logger.warning("DB readiness check failed: %s", type(exc).__name__)
        db_status = "unavailable"

    body = ReadinessResponse(
        status="ok" if db_status == "ok" else "unavailable", checks={"db": db_status}
    )
    code = status.HTTP_200_OK if body.status == "ok" else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=code, content=body.model_dump())
