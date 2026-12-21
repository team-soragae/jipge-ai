"""공통 Logging 설정 테스트."""

import logging

from app.core.logging import setup_logging


def test_setup_logging_hides_httpx_request_logs():
    # httpx INFO 로그에는 인증키가 든 요청 URL이 남으므로 WARNING 미만은 남기지 않는다
    setup_logging("INFO")

    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
