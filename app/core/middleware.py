"""요청 컨텍스트 미들웨어 (순수 ASGI).

- `X-Request-ID`를 이어받거나 새로 생성해 로그·에러 응답·응답 헤더에 포함합니다.
- 요청 처리 결과(메서드, 경로, 상태 코드, 소요 시간)를 로그로 남깁니다.
- 순수 ASGI로 구현해 SSE 같은 스트리밍 응답이 끝날 때까지 request_id가 유지됩니다.
  (스트리밍 응답의 소요 시간은 스트림 종료 시점까지 측정됩니다)
"""

import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.exceptions import unhandled_error_response
from app.core.logging import request_id_ctx

REQUEST_ID_HEADER = "X-Request-ID"
# 로그 위조 방지를 위해 허용 문자·길이를 제한하고, 벗어나면 새로 생성
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

logger = logging.getLogger("app.request")


def _resolve_request_id(scope: Scope) -> str:
    for key, value in scope.get("headers", []):
        if key == b"x-request-id":
            candidate = value.decode("latin-1")
            if _REQUEST_ID_PATTERN.match(candidate):
                return candidate
    return uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(scope)
        token = request_id_ctx.set(request_id)
        start = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("Unhandled exception")
            if response_started:
                raise
            # request_id가 유효한 상태에서 공통 에러 응답을 직접 반환
            await unhandled_error_response()(scope, receive, send_with_request_id)
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000
            logger.info(
                '"%s %s" %d %.1fms', scope["method"], scope["path"], status_code, elapsed_ms
            )
            request_id_ctx.reset(token)
