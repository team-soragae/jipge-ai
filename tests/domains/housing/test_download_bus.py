"""버스 원본 다운로드 테스트. 실제 API 대신 httpx.MockTransport로 응답을 흉내 낸다."""

import json

import httpx
import pytest

from app.domains.housing.batch import download_bus
from app.domains.housing.batch.download_bus import (
    StopDownload,
    download_route_list,
    download_stations,
    is_commute_route,
    parse_response,
)

KEY = "test-key"


def body(items, code="0", msg="정상적으로 처리되었습니다."):
    return json.dumps(
        {"msgHeader": {"headerCd": code, "headerMsg": msg}, "msgBody": {"itemList": items}},
        ensure_ascii=False,
    )


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(download_bus.time, "sleep", lambda _seconds: None)


def client_with(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_response_returns_items():
    assert parse_response(body([{"busRouteId": "1"}])) == [{"busRouteId": "1"}]


def test_parse_response_wraps_single_item_and_no_result():
    assert parse_response(body({"busRouteId": "1"})) == [{"busRouteId": "1"}]
    assert parse_response(body(None, code="4", msg="결과가 없습니다.")) == []


@pytest.mark.parametrize(
    "text",
    [
        body([], code="7", msg="인증 실패"),
        "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>22</returnReasonCode>"
        "</cmmMsgHeader></OpenAPI_ServiceResponse>",
    ],
)
def test_parse_response_stops_on_error(text):
    with pytest.raises(StopDownload):
        parse_response(text)


def test_download_route_list_merges_search_terms_and_saves(tmp_path, monkeypatch):
    # Arrange: 검색어 2개가 같은 노선(2)을 함께 돌려준다
    monkeypatch.setattr(download_bus, "SEARCH_TERMS", ("1", "2"))
    responses = {
        "1": [{"busRouteId": "1", "busRouteNm": "11"}, {"busRouteId": "2", "busRouteNm": "12"}],
        "2": [{"busRouteId": "2", "busRouteNm": "12"}],
    }

    def handler(request):
        assert request.url.params["resultType"] == "json"
        return httpx.Response(200, text=body(responses[request.url.params["strSrch"]]))

    # Act
    with client_with(handler) as client:
        routes, calls = download_route_list(client, KEY, tmp_path)

    # Assert
    assert [r["busRouteId"] for r in routes] == ["1", "2"]
    assert calls == 2
    assert sorted(p.name for p in (tmp_path / "route_list").iterdir()) == ["1.json", "2.json"]


def test_download_stations_skips_saved_and_respects_max_calls(tmp_path):
    # Arrange: 노선 A는 이미 받았다
    (tmp_path / "stations").mkdir()
    (tmp_path / "stations" / "A.json").write_text(body([]), encoding="utf-8")
    requested = []

    def handler(request):
        requested.append(request.url.params["busRouteId"])
        return httpx.Response(200, text=body([{"seq": "1"}]))

    # Act
    with client_with(handler) as client:
        calls = download_stations(client, KEY, tmp_path, ["A", "B", "C"], max_calls=1)

    # Assert
    assert requested == ["B"]
    assert calls == 1
    assert not (tmp_path / "stations" / "C.json").exists()


def test_download_stations_does_not_save_error_response(tmp_path):
    def handler(_request):
        return httpx.Response(
            200, text="<OpenAPI_ServiceResponse>LIMITED</OpenAPI_ServiceResponse>"
        )

    with client_with(handler) as client, pytest.raises(StopDownload):
        download_stations(client, KEY, tmp_path, ["A"], max_calls=10)

    assert not (tmp_path / "stations" / "A.json").exists()


@pytest.mark.parametrize(
    ("route_type", "expected"),
    [
        ("3", True),
        ("4", True),
        ("2", True),
        ("6", True),
        ("5", True),
        ("8", False),
        ("1", False),
        ("15", False),
        (None, False),
    ],
)
def test_is_commute_route(route_type, expected):
    assert is_commute_route({"routeType": route_type}) is expected
