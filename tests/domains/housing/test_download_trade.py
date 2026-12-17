"""매매 원본 다운로드 테스트. 실제 API 대신 httpx.MockTransport로 응답을 흉내 낸다."""

import httpx
import pytest

from app.domains.housing.batch import download_rent, download_trade
from app.domains.housing.batch.download_rent import download_type
from app.domains.housing.batch.download_trade import TRADE_APIS

OK_XML = (
    "<response><header><resultCode>000</resultCode></header>"
    "<body><items></items><totalCount>1</totalCount></body></response>"
)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(download_rent.time, "sleep", lambda _seconds: None)


def test_trade_apis_cover_all_types():
    assert set(TRADE_APIS) == set(download_rent.RENT_APIS)
    assert TRADE_APIS["ROW_HOUSE"][0] == "RTMSDataSvcRHTrade2"


def test_download_type_uses_trade_api_and_folder(tmp_path):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=OK_XML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        calls = download_type(
            client,
            "test-key",
            "ROW_HOUSE",
            ["11440"],
            ["202611"],
            apis=TRADE_APIS,
            out_dir=tmp_path,
        )

    assert calls == 1
    assert requests[0].url.path.endswith("/RTMSDataSvcRHTrade2/getRTMSDataSvcRHTrade2")
    assert (tmp_path / "ROW_HOUSE" / "11440" / "202611_p1.xml").exists()


def test_main_reads_trade_folder_by_default():
    assert download_trade.OUT_DIR.as_posix() == "data/raw/trade"
