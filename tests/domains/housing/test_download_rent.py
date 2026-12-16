"""전월세 원본 다운로드 테스트. 실제 API 대신 httpx.MockTransport로 응답을 흉내 낸다."""

from datetime import date

import httpx
import pytest

from app.domains.housing.batch import download_rent
from app.domains.housing.batch.download_rent import (
    StopDownload,
    download_type,
    load_seoul_gu_codes,
    parse_response,
    recent_months,
)

FAKE_KEY = "test-key"


def ok_xml(total: int) -> str:
    return (
        "<response><header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>"
        f"<body><items></items><totalCount>{total}</totalCount></body></response>"
    )


def test_recent_months_crosses_year():
    assert recent_months(3, today=date(2026, 2, 10)) == ["202602", "202601", "202512"]


def test_parse_response_returns_total_count():
    assert parse_response(ok_xml(1234)) == 1234


def test_parse_response_traffic_exceeded():
    xml = (
        "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>22</returnReasonCode>"
        "<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>"
        "</cmmMsgHeader></OpenAPI_ServiceResponse>"
    )
    with pytest.raises(StopDownload, match="일일 호출 제한 초과"):
        parse_response(xml)


def test_parse_response_not_xml():
    with pytest.raises(StopDownload, match="XML이 아닌 응답"):
        parse_response("Unexpected errors")


def test_load_seoul_gu_codes(tmp_path):
    path = tmp_path / "bjd.txt"
    lines = [
        "법정동코드\t법정동명\t폐지여부",
        "1100000000\t서울특별시\t존재",
        "1111000000\t서울특별시 종로구\t존재",
        "1111010100\t서울특별시 종로구 청운동\t존재",
        "1144000000\t서울특별시 마포구\t존재",
        "4111000000\t경기도 수원시\t존재",
    ]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="cp949", newline="")

    assert load_seoul_gu_codes(path) == ["11110", "11440"]


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(download_rent, "OUT_DIR", tmp_path)
    monkeypatch.setattr(download_rent.time, "sleep", lambda _seconds: None)
    return tmp_path


def make_client(requests: list[httpx.Request], total: int = 1500) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=ok_xml(total))

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_type_fetches_all_pages_and_saves(out_dir):
    requests: list[httpx.Request] = []

    with make_client(requests) as client:
        calls = download_type(client, FAKE_KEY, "APT", ["11440"], ["202611"])

    assert calls == 2  # 1500건 → 1000건씩 2페이지
    assert [r.url.params["pageNo"] for r in requests] == ["1", "2"]
    assert (out_dir / "APT" / "11440" / "202611_p1.xml").exists()
    assert (out_dir / "APT" / "11440" / "202611_p2.xml").exists()


def test_download_type_skips_saved_months_but_refreshes_recent(out_dir):
    for month in ("202611", "202610"):
        for page in (1, 2):
            path = out_dir / "APT" / "11440" / f"{month}_p{page}.xml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(ok_xml(1500), encoding="utf-8")
    requests: list[httpx.Request] = []

    with make_client(requests) as client:
        calls = download_type(
            client,
            FAKE_KEY,
            "APT",
            ["11440"],
            ["202611", "202610"],
            refresh_months=frozenset({"202611"}),
        )

    assert calls == 2
    assert {r.url.params["DEAL_YMD"] for r in requests} == {"202611"}


def test_download_type_stops_on_auth_error(out_dir):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(StopDownload, match="HTTP 403"),
    ):
        download_type(client, FAKE_KEY, "APT", ["11440"], ["202611"])
