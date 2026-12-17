"""한국은행 기준 금리 수집. (ai #39, 담당: 혜빈)

전월세 전환율 계산(D-27)에 쓰는 기준 금리로 한국은행 ECOS의 "예금은행 정기예금 가중평균금리
(신규취급액 기준)"를 월별로 받아 base_rates(테이블 정의서 v2.0) 형식의 CSV로 저장한다.
한국은행은 보통 1~2개월 늦게 발표하므로 최근 달은 비어 있을 수 있고, 가장 최근 값을 쓴다.

실행 예:
    uv run python -m app.domains.housing.batch.collect_base_rate
    uv run python -m app.domains.housing.batch.collect_base_rate --months 3
"""

import argparse
import csv
import json
import logging
from dataclasses import astuple, dataclass, fields
from datetime import date
from pathlib import Path

import httpx

from app.core.logging import setup_logging
from app.domains.housing.batch.download_rent import recent_months
from app.domains.housing.config import get_housing_settings

logger = logging.getLogger(__name__)

BASE_URL = "https://ecos.bok.or.kr/api/StatisticSearch"
STAT_CODE = "121Y002"  # 1.3.3.1.1. 예금은행 수신금리(신규취급액 기준)
ITEM_CODE = "BEABAA211"  # 정기예금
SOURCE = "한국은행 ECOS 121Y002 예금은행 정기예금 가중평균금리(신규취급액)"
NO_DATA_CODE = "INFO-200"
TIMEOUT_SEC = 10

RAW_DIR = Path("data/raw/base_rate")
OUT_FILE = Path("data/processed/base_rates.csv")


class CollectError(Exception):
    """인증키 오류 등 수집을 멈춰야 하는 오류."""


@dataclass(frozen=True)
class BaseRate:
    """base_rates 한 행 (collected_at은 DB가 채운다)."""

    base_month: str  # YYYY-MM
    rate: float  # 연 %
    source: str


def build_url(key: str, start: str, end: str, rows: int) -> str:
    """ECOS는 인증키를 주소 경로에 넣는다. 이 주소는 로그에 남기지 않는다."""
    return f"{BASE_URL}/{key}/json/kr/1/{rows}/{STAT_CODE}/M/{start}/{end}/{ITEM_CODE}"


def parse_response(payload: dict) -> list[BaseRate]:
    """ECOS 응답을 월별 금리로 바꾼다. 해당 기간에 값이 없으면 빈 목록."""
    if "RESULT" in payload:
        code = payload["RESULT"].get("CODE", "")
        if code == NO_DATA_CODE:
            return []
        raise CollectError(f"{code} {payload['RESULT'].get('MESSAGE', '')}")

    rates = []
    for row in payload["StatisticSearch"]["row"]:
        ym, value = row["TIME"], row["DATA_VALUE"]
        rates.append(BaseRate(base_month=f"{ym[:4]}-{ym[4:]}", rate=float(value), source=SOURCE))
    return sorted(rates, key=lambda r: r.base_month)


def fetch(client: httpx.Client, key: str, start: str, end: str, rows: int) -> dict:
    try:
        resp = client.get(build_url(key, start, end, rows))
    except httpx.TransportError as e:
        # 예외 메시지에 인증키가 든 주소가 있으므로 예외 종류만 남긴다
        raise CollectError(f"연결 실패({type(e).__name__})") from None
    if resp.status_code != 200:
        raise CollectError(f"HTTP {resp.status_code}")
    return resp.json()


def write_csv(rates: list[BaseRate], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([fld.name for fld in fields(BaseRate)])
        writer.writerows(astuple(rate) for rate in rates)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="한국은행 기준 금리(정기예금 평균 금리) 수집")
    parser.add_argument(
        "--months", type=int, default=25, help="이번 달부터 거꾸로 받을 개월 수 (기본 25)"
    )
    args = parser.parse_args(argv)

    setup_logging()
    # httpx는 INFO 로그에 요청 주소(인증키 포함)를 남기므로 WARNING으로 올린다
    logging.getLogger("httpx").setLevel(logging.WARNING)

    secret = get_housing_settings().ecos_api_key
    if secret is None:
        logger.error(".env에 HOUSING_ECOS_API_KEY가 없습니다.")
        return 1

    months = recent_months(args.months, date.today())
    start, end = months[-1], months[0]
    try:
        with httpx.Client(timeout=TIMEOUT_SEC) as client:
            payload = fetch(client, secret.get_secret_value(), start, end, args.months)
        rates = parse_response(payload)
    except CollectError as e:
        logger.error("수집 실패: %s", e)
        return 1
    if not rates:
        logger.error("%s~%s 기간에 금리 값이 없습니다.", start, end)
        return 1

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / f"{start}_{end}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csv(rates, OUT_FILE)
    latest = rates[-1]
    logger.info(
        "금리 %d개월 저장: %s (최신 %s %.2f%%)",
        len(rates),
        OUT_FILE,
        latest.base_month,
        latest.rate,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
