"""공통 설정 테스트."""

import pytest

from app.core.config import Settings


@pytest.mark.parametrize("value, expected", [("", None), ("2", 2)])
def test_test_round_can_be_empty(monkeypatch: pytest.MonkeyPatch, value: str, expected) -> None:
    """compose가 빈 값을 넘겨도 서버가 켜져야 한다."""
    monkeypatch.setenv("TEST_ROUND", value)
    assert Settings().test_round == expected
