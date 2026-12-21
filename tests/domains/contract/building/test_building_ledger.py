"""건축물대장 API 테스트. 실제 API 대신 httpx.MockTransport로 응답을 흉내 낸다."""

import httpx
import pytest
from pydantic import SecretStr

from app.domains.contract.building import building_ledger
from app.domains.contract.building.building_ledger import (
    BuildingLedgerAPIError,
    IncompleteResultError,
    fetch_building_ledger,
    parse_items,
)
from app.domains.contract.config import ContractSettings


def _body(items: list[dict] | dict | None, total: int, code: str = "00") -> dict:
    body: dict = {"totalCount": total}
    if items is not None:
        body["items"] = {"item": items}
    return {"response": {"header": {"resultCode": code, "resultMsg": "OK"}, "body": body}}


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    # Encoding 키(%2B 포함)를 넣어도 한 번 디코딩해서 보낸다
    settings = ContractSettings(_env_file=None, data_go_kr_api_key=SecretStr("abc%2Bdef"))
    monkeypatch.setattr(building_ledger, "get_contract_settings", lambda: settings)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- parse_items -----------------------------------------------------------


def test_parse_items_wraps_single_item_in_list():
    assert parse_items(_body({"a": 1}, 1)) == ([{"a": 1}], 1)


def test_parse_items_returns_empty_when_no_items():
    assert parse_items(_body(None, 0)) == ([], 0)


def test_parse_items_raises_on_error_result_code():
    with pytest.raises(BuildingLedgerAPIError) as exc_info:
        parse_items(_body(None, 0, code="30"))
    assert "30" in str(exc_info.value.cause)


@pytest.mark.parametrize("data", [None, [], {"response": "x"}])
def test_parse_items_raises_on_unexpected_structure(data):
    with pytest.raises(BuildingLedgerAPIError):
        parse_items(data)


# --- fetch_building_ledger -------------------------------------------------


@pytest.mark.anyio
async def test_fetch_sends_address_params_and_decoded_key(address):
    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert request.url.path.endswith("/getBrTitleInfo")
        assert params["serviceKey"] == "abc+def"
        assert params["sigunguCd"] == "11440"
        assert params["bjdongCd"] == "12500"
        assert params["platGbCd"] == "0"
        assert params["bun"] == "0123"
        assert params["ji"] == "0004"
        return httpx.Response(200, json=_body([{"bldNm": "테스트"}], 1))

    async with _client(handler) as client:
        items = await fetch_building_ledger("title", address, client=client)

    assert items == [{"bldNm": "테스트"}]


@pytest.mark.anyio
async def test_fetch_drops_empty_extra_params(address):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["dongNm"] == "101동"
        assert "hoNm" not in request.url.params
        return httpx.Response(200, json=_body([], 0))

    async with _client(handler) as client:
        await fetch_building_ledger(
            "expos", address, extra_params={"dongNm": "101동", "hoNm": ""}, client=client
        )


@pytest.mark.anyio
async def test_fetch_collects_all_pages(address):
    pages = {1: [{"n": 1}, {"n": 2}], 2: [{"n": 3}]}

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["pageNo"])
        return httpx.Response(200, json=_body(pages[page], 3))

    async with _client(handler) as client:
        items = await fetch_building_ledger("expos", address, num_of_rows=2, client=client)

    assert items == [{"n": 1}, {"n": 2}, {"n": 3}]


@pytest.mark.anyio
async def test_fetch_raises_incomplete_when_page_limit_reached(address):
    async with _client(lambda _req: httpx.Response(200, json=_body([{"n": 1}], 5))) as client:
        with pytest.raises(IncompleteResultError) as exc_info:
            await fetch_building_ledger("expos", address, num_of_rows=1, max_pages=2, client=client)

    assert exc_info.value.total_count == 5
    assert len(exc_info.value.items) == 2


@pytest.mark.anyio
async def test_fetch_raises_incomplete_when_page_is_empty_too_early(address):
    responses = iter(
        [httpx.Response(200, json=_body([{"n": 1}], 3)), httpx.Response(200, json=_body(None, 3))]
    )

    async with _client(lambda _req: next(responses)) as client:
        with pytest.raises(IncompleteResultError):
            await fetch_building_ledger("expos", address, num_of_rows=1, client=client)


@pytest.mark.anyio
async def test_fetch_raises_on_xml_response(address):
    xml = (
        "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
        "</cmmMsgHeader></OpenAPI_ServiceResponse>"
    )

    async with _client(lambda _req: httpx.Response(200, text=xml)) as client:
        with pytest.raises(BuildingLedgerAPIError):
            await fetch_building_ledger("title", address, client=client)


@pytest.mark.anyio
async def test_fetch_retries_once_after_timeout(address):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json=_body([{"n": 1}], 1))

    async with _client(handler) as client:
        assert await fetch_building_ledger("title", address, client=client) == [{"n": 1}]
    assert calls == 2


@pytest.mark.anyio
async def test_fetch_error_does_not_expose_key(address):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connect failed", request=request)

    async with _client(handler) as client:
        with pytest.raises(BuildingLedgerAPIError) as exc_info:
            await fetch_building_ledger("title", address, client=client)

    assert "abc" not in str(exc_info.value)
    assert "abc" not in str(exc_info.value.cause)


@pytest.mark.anyio
async def test_fetch_does_not_retry_client_error(address):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403)

    async with _client(handler) as client:
        with pytest.raises(BuildingLedgerAPIError):
            await fetch_building_ledger("title", address, client=client)
    assert calls == 1


@pytest.mark.anyio
async def test_fetch_raises_when_key_missing(address, monkeypatch):
    monkeypatch.delenv("CONTRACT_DATA_GO_KR_API_KEY", raising=False)
    settings = ContractSettings(_env_file=None)
    monkeypatch.setattr(building_ledger, "get_contract_settings", lambda: settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("키가 없으면 API를 호출하지 않는다")

    async with _client(handler) as client:
        with pytest.raises(BuildingLedgerAPIError):
            await fetch_building_ledger("title", address, client=client)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"operation_key": "unknown"}, "알 수 없는 오퍼레이션"),
        ({"operation_key": "title", "num_of_rows": 0}, "num_of_rows"),
        ({"operation_key": "title", "max_pages": 0}, "max_pages"),
    ],
)
async def test_fetch_validates_arguments(address, kwargs, message):
    key = kwargs.pop("operation_key")
    with pytest.raises(ValueError, match=message):
        await fetch_building_ledger(key, address, **kwargs)


@pytest.mark.anyio
@pytest.mark.parametrize("error_type", [httpx.DecodingError, httpx.TooManyRedirects])
async def test_fetch_wraps_non_transport_request_error(address, error_type):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error_type("bad", request=request)

    async with _client(handler) as client:
        with pytest.raises(BuildingLedgerAPIError):
            await fetch_building_ledger("title", address, client=client)
    assert calls == 1


def test_error_cause_is_not_sent_in_response_detail():
    # 공통 오류 처리기는 detail을 응답에 담으므로 내부 원인은 cause에만 둔다
    error = BuildingLedgerAPIError("[30] SERVICE KEY IS NOT REGISTERED ERROR.")

    assert error.detail is None
    assert error.message == "건축물대장 조회에 실패했습니다."
    assert "30" in error.cause
