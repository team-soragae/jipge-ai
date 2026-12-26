"""공통 Logging 설정 테스트."""

import logging

import pytest

from app.core.logging import setup_logging


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
@pytest.mark.parametrize("logger_name", ["httpx", "httpx2"])
def test_setup_logging_hides_httpx_request_logs(logger_name: str, level: str) -> None:
    # httpx INFO 로그에는 인증키가 든 요청 URL이 남으므로, 서버 로그 수준과 상관없이
    # WARNING 미만은 남기지 않는다
    setup_logging(level)

    assert logging.getLogger(logger_name).getEffectiveLevel() == logging.WARNING
