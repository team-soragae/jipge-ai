"""도메인 단독 실행 API가 운영에서만 막히는지 확인한다(ai #133). DB 없이 돈다."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings

RECOMMEND = "/ai/v1/housing/recommend"


@pytest.fixture
def prod(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """앱을 만든 뒤 요청할 때만 운영 설정이 되게 한다(앱 시작 검사는 로컬 그대로)."""
    monkeypatch.setenv("APP_ENV", "prod")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_dev_only_route_is_open_outside_prod(client: TestClient) -> None:
    """로컬에서는 주소가 열려 있어서, 빈 본문이면 입력 검사(422)까지 간다."""
    res = client.post(RECOMMEND, json={})

    assert res.status_code == 422


def test_dev_only_route_is_not_found_in_prod(client: TestClient, prod: None) -> None:
    """운영에서는 본문을 읽기 전에 없는 주소처럼 404를 돌려준다."""
    res = client.post(RECOMMEND, json={})

    assert res.status_code == 404
    assert res.json()["code"] == "NOT_FOUND"


def test_public_route_is_not_blocked_in_prod(client: TestClient, prod: None) -> None:
    """화면이 부르는 계약 공개 API는 운영에서도 열려 있다. 로그인 없이 부르면 404가 아니라 401."""
    res = client.get("/ai/v1/addresses", params={"keyword": "서울 강남구"})

    assert res.status_code == 401
