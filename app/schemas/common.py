"""공통 응답 스키마."""

from typing import Any

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    """에러 응답 본문 (jipge-backend와 형식 합의 전 잠정안)."""

    code: str = Field(description="에러 코드 (예: VALIDATION_ERROR)")
    message: str = Field(description="사용자/클라이언트에 노출 가능한 메시지")
    detail: Any = Field(default=None, description="추가 정보 (민감정보 포함 금지)")
    request_id: str = Field(description="요청 추적 ID (X-Request-ID)")


class HealthResponse(BaseModel):
    status: str = "ok"
    app: str
    env: str


class ReadinessResponse(BaseModel):
    status: str = Field(description="ok | unavailable")
    checks: dict[str, str] = Field(description="의존성별 상태 (예: {'db': 'ok'})")
