"""FastAPI 애플리케이션 진입점.

실행: uv run uvicorn app.main:app --reload
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.api.router import api_router
from app.clients.valkey import close_valkey
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware import RequestContextMiddleware
from app.db.session import dispose_engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    llm = "ON" if settings.llm_on else "OFF"
    logger.info("%s started (env=%s, llm=%s)", settings.app_name, settings.app_env, llm)
    yield
    await dispose_engine()
    await close_valkey()
    logger.info("%s stopped", settings.app_name)


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(
        title="Jipge AI",
        description="집게 - 청년 1인 가구 맞춤형 주거 AI Agent 서버",
        version="0.1.0",
        debug=settings.debug,
        lifespan=lifespan,
        # 운영 환경에서는 API 문서를 노출하지 않음
        docs_url=None if settings.app_env == "prod" else "/docs",
        redoc_url=None,
    )

    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(api_router)
    return app


app = create_app()
