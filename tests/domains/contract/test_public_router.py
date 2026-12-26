"""주소 검색 API 경로 테스트 (GET /ai/v1/addresses, ai #95·#61).

도로명주소 API 대신 가짜 검색 함수를 쓴다. 주소는 실제 주소가 아닌 테스트용 값이다.
"""

import pytest

from app.domains.contract import service
from app.domains.contract.building.address_api import (
    AddressAPIError,
    AddressKeywordError,
    AddressSearchResult,
)

URL = "/ai/v1/addresses"
JUSO = {
    "roadAddr": "서울특별시 마포구 테스트로 1",
    "jibunAddr": "서울특별시 마포구 테스트동 123-4",
    "bdNm": "테스트빌라",
    "zipNo": "01234",
    "admCd": "1144012500",
    "mtYn": "0",
    "lnbrMnnm": "123",
    "lnbrSlno": "4",
}


@pytest.fixture
def member(client, login):
    login(client, "1")
    return client


class FakeSearch:
    """가짜 주소 검색. 불린 검색어를 모으고, 돌려줄 결과 항목을 테스트에서 바꿀 수 있다."""

    def __init__(self) -> None:
        self.keywords: list[str] = []
        self.items: list[dict[str, str]] = [JUSO]

    async def __call__(self, keyword: str, *, page: int, size: int) -> AddressSearchResult:
        self.keywords.append(keyword)
        return AddressSearchResult(items=self.items, total_count=len(self.items))


@pytest.fixture
def search(monkeypatch) -> FakeSearch:
    fake = FakeSearch()
    monkeypatch.setattr(service, "search_addresses", fake)
    return fake


def test_returns_candidates_in_camel_case(member, search):
    response = member.get(URL, params={"keyword": "테스트로", "page": 2, "size": 5})

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {
                "roadAddress": "서울특별시 마포구 테스트로 1",
                "jibunAddress": "서울특별시 마포구 테스트동 123-4",
                "buildingName": "테스트빌라",
                "zipCode": "01234",
                "admCd": "1144012500",
                "mtYn": "0",
                "bun": "0123",  # 건축물대장 조회 형식 4자리
                "ji": "0004",
            }
        ],
        "totalCount": 1,
        "page": 2,
    }


def test_requires_login(client, search):
    """비회원은 막는다. 팀 공용 주소 검색 키의 호출 한도를 지키기 위해서다."""
    response = client.get(URL, params={"keyword": "테스트로"})

    assert response.status_code == 401
    assert search.keywords == []


def test_old_contract_path_is_gone(member, search):
    assert (
        member.get("/ai/v1/contract/addresses", params={"keyword": "테스트로"}).status_code == 404
    )


@pytest.mark.parametrize(
    "params",
    [
        {"keyword": "가"},  # 2글자 미만
        {"keyword": "테스트로", "page": 0},
        {"keyword": "테스트로", "size": 101},
        {},  # 검색어 없음
    ],
)
def test_invalid_query_is_rejected_without_calling_api(member, search, params):
    response = member.get(URL, params=params)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert search.keywords == []


def test_keyword_error_shows_api_message(member, monkeypatch):
    async def keyword_error(keyword: str, *, page: int, size: int) -> AddressSearchResult:
        raise AddressKeywordError("검색어에 특수문자만 넣을 수 없습니다.")

    monkeypatch.setattr(service, "search_addresses", keyword_error)

    response = member.get(URL, params={"keyword": "!!!!"})

    assert response.status_code == 422
    assert response.json()["message"] == "검색어에 특수문자만 넣을 수 없습니다."


def test_api_failure_is_502_without_detail(member, monkeypatch):
    async def api_error(keyword: str, *, page: int, size: int) -> AddressSearchResult:
        raise AddressAPIError()

    monkeypatch.setattr(service, "search_addresses", api_error)

    response = member.get(URL, params={"keyword": "테스트로"})

    assert response.status_code == 502
    assert response.json()["code"] == "EXTERNAL_API_ERROR"
    assert response.json()["detail"] is None


def test_item_without_codes_is_skipped(member, search):
    """코드 값이 빠진 항목은 고를 수 없으니 빼고, 나머지는 정상으로 돌려준다."""
    search.items.append({k: v for k, v in JUSO.items() if k != "admCd"})

    response = member.get(URL, params={"keyword": "테스트로"})

    assert response.status_code == 200
    assert len(response.json()["items"]) == 1
