"""기준 금리 수집 테스트. 실제 ECOS 대신 httpx.MockTransport로 응답을 흉내 낸다."""

import csv

import httpx
import pytest

from app.domains.housing.batch.collect_base_rate import (
    SOURCE,
    BaseRate,
    CollectError,
    build_url,
    fetch,
    parse_response,
    write_csv,
)


def ecos_rows(*pairs: tuple[str, str]) -> dict:
    rows = [
        {"STAT_CODE": "121Y002", "ITEM_CODE1": "BEABAA211", "TIME": ym, "DATA_VALUE": value}
        for ym, value in pairs
    ]
    return {"StatisticSearch": {"list_total_count": len(rows), "row": rows}}


def test_build_url_puts_item_and_period():
    url = build_url("test-key", "202411", "202611", 25)
    assert url.endswith("/test-key/json/kr/1/25/121Y002/M/202411/202611/BEABAA211")


def test_parse_response_sorts_by_month():
    rates = parse_response(ecos_rows(("202610", "2.75"), ("202609", "2.8")))

    assert rates == [
        BaseRate(base_month="2026-09", rate=2.8, source=SOURCE),
        BaseRate(base_month="2026-10", rate=2.75, source=SOURCE),
    ]


def test_parse_response_no_data_is_empty():
    payload = {"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}}
    assert parse_response(payload) == []


def test_parse_response_invalid_key_raises():
    payload = {"RESULT": {"CODE": "INFO-100", "MESSAGE": "인증키가 유효하지 않습니다."}}
    with pytest.raises(CollectError, match="INFO-100"):
        parse_response(payload)


def test_fetch_http_error():
    transport = httpx.MockTransport(lambda _request: httpx.Response(500, text="error"))
    with httpx.Client(transport=transport) as client, pytest.raises(CollectError, match="500"):
        fetch(client, "test-key", "202601", "202612", 12)


def test_fetch_connection_error_hides_url():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("failed", request=request)

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(CollectError) as excinfo,
    ):
        fetch(client, "secret-key", "202601", "202612", 12)
    assert "secret-key" not in str(excinfo.value)


def test_write_csv(tmp_path):
    path = tmp_path / "out" / "base_rates.csv"
    write_csv([BaseRate("2026-10", 2.75, SOURCE)], path)

    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows == [{"base_month": "2026-10", "rate": "2.75", "source": SOURCE}]
