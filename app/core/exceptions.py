"""공통 예외 계층과 FastAPI 예외 핸들러.

- 도메인/Agent 코드는 상황에 맞는 `JipgeError` 하위 클래스를 raise 합니다.
- 핸들러가 이를 `ErrorResponse` 형식으로 변환합니다.
- 예상하지 못한 예외는 내부 정보를 숨기고 500 응답으로 변환하며, 상세 내용은 로그에만 남깁니다.
- 에러 응답 형식은 jipge-backend와 최종 합의 전까지 잠정안입니다.
"""

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_ctx
from app.schemas.common import ErrorResponse

logger = logging.getLogger(__name__)


class JipgeError(Exception):
    """서비스 공통 최상위 예외."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "INTERNAL_ERROR"
    message: str = "서버 내부 오류가 발생했습니다."

    def __init__(self, message: str | None = None, *, detail: Any = None) -> None:
        self.message = message or self.message
        self.detail = detail
        self.headers: dict[str, str] = {}  # 응답에 함께 보낼 헤더 (예: Retry-After)
        super().__init__(self.message)


class BadRequestError(JipgeError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "BAD_REQUEST"
    message = "잘못된 요청입니다."


class NotFoundError(JipgeError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"
    message = "요청한 리소스를 찾을 수 없습니다."


class DomainError(JipgeError):
    """도메인 비즈니스 규칙 위반 (예: 판정에 필요한 조건 누락)."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "DOMAIN_ERROR"
    message = "요청을 처리할 수 없습니다."


class ExternalAPIError(JipgeError):
    """외부 API(공공데이터, OCR, LLM 등) 호출 실패."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "EXTERNAL_API_ERROR"
    message = "외부 서비스 호출에 실패했습니다."


def _error_response(status_code: int, code: str, message: str, detail: Any = None) -> JSONResponse:
    body = ErrorResponse(code=code, message=message, detail=detail, request_id=request_id_ctx.get())
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


async def jipge_error_handler(_: Request, exc: JipgeError) -> JSONResponse:
    logger.warning("%s: %s", exc.code, exc.message)
    response = _error_response(exc.status_code, exc.code, exc.message, exc.detail)
    response.headers.update(exc.headers)
    return response


_HTTP_ERROR_CODES = {
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
}


async def http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    """존재하지 않는 경로(404) 등 프레임워크 수준 HTTP 오류도 공통 형식으로 변환합니다."""
    response = _error_response(
        exc.status_code,
        _HTTP_ERROR_CODES.get(exc.status_code, "HTTP_ERROR"),
        str(exc.detail),
    )
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return _error_response(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "VALIDATION_ERROR",
        "요청 값이 올바르지 않습니다.",
        detail=[{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()],
    )


def unhandled_error_response() -> JSONResponse:
    """예상하지 못한 예외에 대한 500 응답. 내부 정보는 노출하지 않습니다."""
    return _error_response(JipgeError.status_code, JipgeError.code, JipgeError.message)


async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """RequestContextMiddleware 밖에서 발생한 예외를 위한 최종 안전망."""
    logger.exception("Unhandled exception", exc_info=exc)
    return unhandled_error_response()


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(JipgeError, jipge_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
