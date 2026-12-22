"""주소 검색 API 테스트. 실제 API 대신 httpx.MockTransport로 응답을 흉내 낸다.

주소는 실제 주소가 아닌 테스트용 값이다.
"""

import httpx
import pytest
from pydantic import SecretStr

from app.domains.contract.building import address_api
from app.domains.contract.building.address_api import (
    AddressAPIError,
    AddressKeywordError,
    extract_address_info,
    get_address_info,
    search_addresses,
)
from app.domains.contract.config import ContractSettings

JUSO = {
    "admCd": "1144012500",
    "mtYn": "0",
    "lnbrMnnm": "123",
    "lnbrSlno": "4",
    "bdMgtSn": "1144012500101230004000001",
    "roadAddr": "서울특별시 마포구 테스트로 1",
    "bdKdcd": "1",
}


def _body(
    juso: list[dict] | None, error_code: str = "0", message: str = "정상", total: int | None = None
) -> dict:
    common = {"errorCode": error_code, "errorMessage": message}
    if total is not None:
        common["totalCount"] = str(total)
    return {"results": {"common": common, "juso": juso}}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    settings = ContractSettings(addr_api_key=SecretStr("test-key"))
    monkeypatch.setattr(address_api, "get_contract_settings", lambda: settings)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.anyio
async def test_get_address_info_returns_first_result():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.params["confmKey"] == "test-key"
        assert request.url.params["keyword"] == "테스트로 1"
        assert request.url.params["countPerPage"] == "1"
        return httpx.Response(200, json=_body([JUSO, {**JUSO, "lnbrMnnm": "999"}]))

    async with _client(handler) as client:
        result = await get_address_info("테스트로 1", client=client)

    assert result == JUSO


@pytest.mark.anyio
async def test_get_address_info_returns_none_when_no_result():
    async with _client(lambda _req: httpx.Response(200, json=_body([]))) as client:
        assert await get_address_info("없는 주소", client=client) is None


@pytest.mark.anyio
async def test_get_address_info_raises_on_api_error_code():
    body = _body(None, error_code="E0001", message="승인되지 않은 KEY 입니다.")

    async with _client(lambda _req: httpx.Response(200, json=body)) as client:
        with pytest.raises(AddressAPIError):
            await get_address_info("테스트로 1", client=client)


@pytest.mark.anyio
async def test_get_address_info_retries_once_after_timeout():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json=_body([JUSO]))

    async with _client(handler) as client:
        result = await get_address_info("테스트로 1", client=client)

    assert calls == 2
    assert result == JUSO


@pytest.mark.anyio
async def test_get_address_info_fails_after_second_timeout_without_key_in_message():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    async with _client(handler) as client:
        with pytest.raises(AddressAPIError) as exc_info:
            await get_address_info("테스트로 1", client=client)

    assert "test-key" not in str(exc_info.value)


@pytest.mark.anyio
async def test_get_address_info_retries_once_on_server_error():
    responses = iter([httpx.Response(503), httpx.Response(200, json=_body([JUSO]))])

    async with _client(lambda _req: next(responses)) as client:
        assert await get_address_info("테스트로 1", client=client) == JUSO


@pytest.mark.anyio
async def test_get_address_info_does_not_retry_client_error():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400)

    async with _client(handler) as client:
        with pytest.raises(AddressAPIError):
            await get_address_info("테스트로 1", client=client)

    assert calls == 1


@pytest.mark.anyio
async def test_get_address_info_raises_when_key_missing(monkeypatch):
    # 개발자 PC의 .env와 환경 변수를 읽지 않도록 막는다
    monkeypatch.delenv("CONTRACT_ADDR_API_KEY", raising=False)
    settings = ContractSettings(_env_file=None)
    monkeypatch.setattr(address_api, "get_contract_settings", lambda: settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("키가 없으면 API를 호출하지 않는다")

    async with _client(handler) as client:
        with pytest.raises(AddressAPIError):
            await get_address_info("테스트로 1", client=client)


def test_extract_address_info_formats_codes_for_building_ledger():
    info = extract_address_info(JUSO)

    assert info.adm_cd == "1144012500"
    assert info.sigungu_cd == "11440"
    assert info.bjdong_cd == "12500"
    assert info.bun == "0123"
    assert info.ji == "0004"
    assert info.pnu == "1144012500101230004"


def test_extract_address_info_uses_land_type_2_for_mountain_lot():
    info = extract_address_info({**JUSO, "mtYn": "1", "lnbrMnnm": "69", "lnbrSlno": "1"})

    assert info.mt_yn == "1"
    assert info.pnu == "1144012500200690001"


def test_extract_address_info_pads_missing_sub_number():
    info = extract_address_info({**JUSO, "lnbrSlno": "0"})

    assert info.ji == "0000"


@pytest.mark.anyio
@pytest.mark.parametrize("error_type", [httpx.DecodingError, httpx.TooManyRedirects])
async def test_get_address_info_wraps_non_transport_request_error(error_type):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error_type("bad", request=request)

    async with _client(handler) as client:
        with pytest.raises(AddressAPIError):
            await get_address_info("테스트로 1", client=client)


# --- search_addresses (후보 목록, ai #95) ------------------------------------


@pytest.mark.anyio
async def test_search_addresses_returns_page_and_total():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["currentPage"] == "2"
        assert request.url.params["countPerPage"] == "5"
        return httpx.Response(200, json=_body([JUSO, JUSO], total=12))

    async with _client(handler) as client:
        result = await search_addresses("테스트로", page=2, size=5, client=client)

    assert result.items == [JUSO, JUSO]
    assert result.total_count == 12


@pytest.mark.anyio
async def test_search_addresses_returns_empty_when_no_result():
    body = _body(None, total=0)

    async with _client(lambda _req: httpx.Response(200, json=body)) as client:
        result = await search_addresses("없는 주소", client=client)

    assert result.items == []
    assert result.total_count == 0


@pytest.mark.anyio
async def test_search_addresses_raises_keyword_error_with_api_message():
    body = _body(None, error_code="E0008", message="검색어는 두글자 이상 입력되어야 합니다.")

    async with _client(lambda _req: httpx.Response(200, json=body)) as client:
        with pytest.raises(AddressKeywordError) as exc_info:
            await search_addresses("가", client=client)

    assert exc_info.value.status_code == 422
    assert exc_info.value.message == "검색어는 두글자 이상 입력되어야 합니다."


@pytest.mark.anyio
async def test_search_addresses_raises_api_error_on_unexpected_body():
    async with _client(lambda _req: httpx.Response(200, json={"foo": 1})) as client:
        with pytest.raises(AddressAPIError):
            await search_addresses("테스트로", client=client)


@pytest.mark.anyio
@pytest.mark.parametrize(("page", "size"), [(0, 10), (1, 0), (1, 101)])
async def test_search_addresses_validates_page_and_size(page, size):
    with pytest.raises(ValueError):
        await search_addresses("테스트로", page=page, size=size)
