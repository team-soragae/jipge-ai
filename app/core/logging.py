"""공통 Logging 설정.

모든 로그에 요청 단위 `request_id`를 포함해 Spring Boot ↔ FastAPI 간 요청을 추적합니다.
모듈에서는 `logger = logging.getLogger(__name__)`로 사용합니다.

주의: 사용자 입력 원문, 계약서 OCR 결과 등 개인정보를 로그에 그대로 남기지 않습니다.
"""

import logging
import logging.config
from contextvars import ContextVar

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

LOG_FORMAT = "%(asctime)s %(levelname)-8s [%(name)s] [rid=%(request_id)s] %(message)s"


class RequestIdFilter(logging.Filter):
    """현재 요청의 request_id를 LogRecord에 주입합니다."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        return True


def setup_logging(level: str = "INFO") -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"request_id": {"()": RequestIdFilter}},
            "formatters": {"default": {"format": LOG_FORMAT}},
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "default",
                    "filters": ["request_id"],
                }
            },
            "root": {"level": level, "handlers": ["console"]},
            "loggers": {
                # uvicorn 로그도 동일한 포맷으로 출력
                "uvicorn": {"level": level, "handlers": ["console"], "propagate": False},
                "uvicorn.error": {"level": level, "handlers": ["console"], "propagate": False},
                # 요청 로그는 RequestContextMiddleware가 request_id·소요 시간과 함께 남김
                "uvicorn.access": {"level": "WARNING", "handlers": ["console"], "propagate": False},
                # httpx는 INFO 로그에 요청 URL 전체를 남긴다. 공공데이터포털 serviceKey처럼
                # 인증키를 URL에 넣는 외부 API가 있어 WARNING으로 올린다 (NFR-017).
                # langsmith·Starlette TestClient가 쓰는 별도 패키지 httpx2도 같은 로그를 남긴다
                "httpx": {"level": "WARNING"},
                "httpx2": {"level": "WARNING"},
            },
        }
    )
