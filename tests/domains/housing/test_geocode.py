"""직장 주소 → 좌표 테스트. 카카오 API는 가짜 응답(MockTransport)으로 대신한다. (ai #41)"""

import httpx
import pytest

from app.domains.housing.config import HousingSettings, get_housing_settings
from app.domains.housing.geocode import (
    ADDRESS_URL,
    KEYWORD_URL,
    HousingAddressNotFoundError,
    HousingAddressOutOfRangeError,
    KakaoLocalError,
    geocode_work_address,
)

# 합성 값. 실제 주소·키가 아니다
SEOUL_ADDRESS_DOC = {
    "address_name": "서울 중구 테스트동 1",
    "x": "126.9780",
    "y": "37.5665",
    "address": {"region_1depth_name": "서울"},
    "road_address": None,
}
SEOUL_PLACE_DOC = {"address_name": "서울 강남구 테스트동 2", "x": "127.0276", "y": "37.4979"}
GYEONGGI_DOC = {
    "address_name": "경기 성남시 테스트구 3",
    "x": "127.1",
    "y": "37.4",
    "address": {"region_1depth_name": "경기"},
    "road_address": {"region_1depth_name": "경기"},
}


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setenv("HOUSING_KAKAO_REST_API_KEY", "test-key")
    get_housing_settings.cache_clear()
    yield
    get_housing_settings.cache_clear()


def kakao(address_docs=(), keyword_docs=(), status=200, calls=None):
    """주소·키워드 검색에 정해 둔 결과를 돌려주는 가짜 카카오 서버."""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        url = str(request.url).split("?")[0]
        docs = address_docs if url == ADDRESS_URL else keyword_docs
        assert url in (ADDRESS_URL, KEYWORD_URL)
        return httpx.Response(status, json={"documents": list(docs), "meta": {}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.anyio
async def test_address_search_returns_latitude_longitude():
    calls = []
    loc = await geocode_work_address(
        "서울 중구 테스트로 1", client=kakao([SEOUL_ADDRESS_DOC], calls=calls)
    )
    assert (loc.latitude, loc.longitude) == (37.5665, 126.9780)  # y가 위도, x가 경도
    assert len(calls) == 1  # 주소로 찾았으니 키워드 검색은 안 한다
    assert calls[0].headers["Authorization"] == "KakaoAK test-key"  # 키는 헤더로


@pytest.mark.anyio
async def test_falls_back_to_keyword_search():
    loc = await geocode_work_address("테스트역", client=kakao([], [SEOUL_PLACE_DOC]))
    assert (loc.latitude, loc.sido) == (37.4979, "서울")


@pytest.mark.anyio
async def test_not_found_when_both_searches_empty():
    with pytest.raises(HousingAddressNotFoundError):
        await geocode_work_address("없는곳", client=kakao())


@pytest.mark.anyio
async def test_blank_address_is_not_found_without_calling_api():
    calls = []
    with pytest.raises(HousingAddressNotFoundError):
        await geocode_work_address("  ", client=kakao(calls=calls))
    assert calls == []


@pytest.mark.anyio
async def test_outside_seoul_is_out_of_range():
    with pytest.raises(HousingAddressOutOfRangeError) as e:
        await geocode_work_address("경기 테스트", client=kakao([GYEONGGI_DOC]))
    assert e.value.code == "HOUSING_ADDRESS_OUT_OF_RANGE"


@pytest.mark.anyio
async def test_retries_once_on_server_error_then_fails():
    calls = []
    with pytest.raises(KakaoLocalError):
        await geocode_work_address("서울", client=kakao(status=503, calls=calls))
    assert len(calls) == 2  # 처음 + 재시도 1번


@pytest.mark.anyio
async def test_wrong_key_is_external_error_without_retry():
    calls = []
    with pytest.raises(KakaoLocalError):
        await geocode_work_address("서울", client=kakao(status=401, calls=calls))
    assert len(calls) == 1


@pytest.mark.anyio
async def test_missing_key_is_external_error(monkeypatch):
    # .env 파일도 읽지 않는 빈 설정으로 바꿔 "키가 없을 때"를 만든다
    monkeypatch.setattr(
        "app.domains.housing.geocode.get_housing_settings",
        lambda: HousingSettings(_env_file=None, kakao_rest_api_key=None),
    )
    with pytest.raises(KakaoLocalError):
        await geocode_work_address("서울", client=kakao([SEOUL_ADDRESS_DOC]))
