"""국토부 전월세 실거래가 원본 다운로드. (ai #35, 담당: 혜빈)

서울 25개 구 × 주택 유형 4종 × 최근 N개월의 응답 XML을 그대로 data/raw/rent/에 저장한다.
이미 받은 파일은 건너뛰므로, 하루 호출 제한(API별 10,000회)에 걸려도 다음 날 다시 실행하면
이어서 받는다. 단, 최근 2개월은 신고 기한(계약 후 30일)이 지나지 않아 거래가 계속 늘어나므로
실행할 때마다 다시 받는다. 응답 해석(동 코드 변환 등)은 parse_rent가 한다.
매매 다운로드(download_trade)도 API 목록과 저장 폴더만 바꿔 이 모듈의 run()을 쓴다.

실행 예:
    uv run python -m app.domains.housing.batch.download_rent
    uv run python -m app.domains.housing.batch.download_rent --types ROW_HOUSE --gu 11440 --months 1
"""

import argparse
import logging
import math
import time
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import httpx

from app.core.logging import setup_logging
from app.domains.housing.config import get_housing_settings

logger = logging.getLogger(__name__)

BASE_URL = "https://apis.data.go.kr/1613000"
# 주택 유형 → (서비스 이름, 오퍼레이션 이름)
RENT_APIS: dict[str, tuple[str, str]] = {
    "APT": ("RTMSDataSvcAptRent", "getRTMSDataSvcAptRent"),
    "ROW_HOUSE": ("RTMSDataSvcRHRent", "getRTMSDataSvcRHRent"),
    "OFFICETEL": ("RTMSDataSvcOffiRent", "getRTMSDataSvcOffiRent"),
    "DETACHED": ("RTMSDataSvcSHRent", "getRTMSDataSvcSHRent"),
}
ROWS_PER_PAGE = 1000
REFRESH_MONTHS = 2  # 이번 달·지난달은 늦게 신고된 거래가 추가되므로 매번 다시 받는다
TIMEOUT_SEC = 10
OK_CODES = {"00", "000"}
TRAFFIC_EXCEEDED_CODE = "22"

BJD_FILE = Path("data/raw/bjd_code/법정동코드 전체자료.txt")
OUT_DIR = Path("data/raw/rent")


class StopDownload(Exception):
    """이 주택 유형은 더 받으면 안 되는 오류(호출 제한 초과, 인증키 오류 등)."""


def load_seoul_gu_codes(path: Path = BJD_FILE) -> list[str]:
    """법정동코드 파일에서 현재 존재하는 서울 구 코드(5자리)를 읽는다."""
    codes = []
    with path.open(encoding="cp949") as f:
        next(f)  # 헤더: 법정동코드, 법정동명, 폐지여부
        for line in f:
            code, _name, status = line.rstrip("\r\n").split("\t")
            is_seoul_gu = code.startswith("11") and code.endswith("00000") and code != "1100000000"
            if is_seoul_gu and status == "존재":
                codes.append(code[:5])
    return codes


def recent_months(count: int, today: date | None = None) -> list[str]:
    """이번 달부터 거꾸로 count개월을 YYYYMM 문자열로 돌려준다."""
    today = today or date.today()
    year, month = today.year, today.month
    months = []
    for _ in range(count):
        months.append(f"{year}{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return months


def parse_response(text: str) -> int:
    """정상 응답이면 totalCount를 돌려주고, 아니면 StopDownload를 낸다."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise StopDownload(f"XML이 아닌 응답: {text[:100]!r}") from e

    code = root.findtext("header/resultCode") or root.findtext("cmmMsgHeader/returnReasonCode")
    code = (code or "").strip()
    if code not in OK_CODES:
        msg = root.findtext("header/resultMsg") or root.findtext("cmmMsgHeader/returnAuthMsg")
        msg = (msg or "").strip()
        if code == TRAFFIC_EXCEEDED_CODE:
            msg += " (일일 호출 제한 초과: 내일 다시 실행하면 이어서 받음)"
        raise StopDownload(f"resultCode={code} {msg}")
    return int(root.findtext("body/totalCount") or 0)


def fetch_page(
    client: httpx.Client,
    btype: str,
    key: str,
    gu: str,
    ym: str,
    page: int,
    apis: dict[str, tuple[str, str]] = RENT_APIS,
) -> str | None:
    """한 페이지를 받는다. 연결 실패·서버 오류는 1번 다시 시도하고, 그래도 실패하면 None."""
    service, operation = apis[btype]
    params = {
        "serviceKey": key,
        "LAWD_CD": gu,
        "DEAL_YMD": ym,
        "pageNo": page,
        "numOfRows": ROWS_PER_PAGE,
    }
    for attempt in (1, 2):
        try:
            resp = client.get(f"{BASE_URL}/{service}/{operation}", params=params)
        except httpx.TransportError as e:
            # 예외 메시지에는 인증키가 든 URL이 있으므로 예외 종류만 남긴다
            logger.warning(
                "[%s] %s %s p%d 연결 실패(%s) %d/2", btype, gu, ym, page, type(e).__name__, attempt
            )
            time.sleep(2)
            continue
        if resp.status_code in (401, 403, 429):
            raise StopDownload(f"HTTP {resp.status_code} {resp.text[:100]!r}")
        if resp.status_code >= 500:
            logger.warning(
                "[%s] %s %s p%d 서버 오류 HTTP %d %d/2",
                btype,
                gu,
                ym,
                page,
                resp.status_code,
                attempt,
            )
            time.sleep(2)
            continue
        return resp.text
    return None


def download_type(
    client: httpx.Client,
    key: str,
    btype: str,
    gu_codes: list[str],
    months: list[str],
    refresh_months: frozenset[str] = frozenset(),
    apis: dict[str, tuple[str, str]] = RENT_APIS,
    out_dir: Path | None = None,
) -> int:
    """주택 유형 하나를 받고, 이번에 실제로 호출한 횟수를 돌려준다.

    refresh_months에 든 달은 이미 받은 파일이 있어도 다시 받는다.
    apis·out_dir를 바꾸면 매매처럼 다른 실거래 API도 받을 수 있다(기본: 전월세).
    """
    out_dir = out_dir or OUT_DIR
    calls = 0
    for gu in gu_codes:
        for ym in months:
            page, total_pages = 1, 1
            while page <= total_pages:
                path = out_dir / btype / gu / f"{ym}_p{page}.xml"
                if path.exists() and ym not in refresh_months:
                    text = path.read_text(encoding="utf-8")
                else:
                    text = fetch_page(client, btype, key, gu, ym, page, apis)
                    calls += 1
                    if text is None:
                        break  # 이 달은 저장하지 않았으니 다음 실행 때 다시 받는다
                    parse_response(text)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                    time.sleep(0.1)
                total_pages = max(1, math.ceil(parse_response(text) / ROWS_PER_PAGE))
                page += 1
        logger.info("[%s] %s 완료 (이번 실행 호출 %d회)", btype, gu, calls)
    return calls


def run(
    argv: list[str] | None,
    apis: dict[str, tuple[str, str]],
    out_dir: Path,
    description: str,
) -> int:
    """명령줄 인자를 읽어 apis의 주택 유형들을 out_dir에 받는다."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--months", type=int, default=25, help="이번 달부터 거꾸로 받을 개월 수 (기본 25)"
    )
    parser.add_argument(
        "--types",
        nargs="+",
        choices=list(apis),
        default=list(apis),
        help="받을 주택 유형 (기본: 4종 모두)",
    )
    parser.add_argument("--gu", nargs="+", help="구 코드 5자리 (기본: 서울 25개 구)")
    args = parser.parse_args(argv)

    setup_logging()
    # httpx는 INFO 로그에 요청 URL(인증키 포함)을 남기므로 WARNING으로 올린다
    logging.getLogger("httpx").setLevel(logging.WARNING)

    secret = get_housing_settings().data_go_kr_api_key
    if secret is None:
        logger.error(".env에 HOUSING_DATA_GO_KR_API_KEY가 없습니다.")
        return 1
    key = secret.get_secret_value()

    gu_codes = args.gu or load_seoul_gu_codes()
    months = recent_months(args.months)
    refresh_months = frozenset(months[:REFRESH_MONTHS])
    logger.info("구 %d개 × %s × %s~%s", len(gu_codes), ",".join(args.types), months[-1], months[0])

    total_calls = 0
    with httpx.Client(timeout=TIMEOUT_SEC) as client:
        for btype in args.types:
            try:
                total_calls += download_type(
                    client, key, btype, gu_codes, months, refresh_months, apis, out_dir
                )
            except StopDownload as e:
                logger.error("[%s] 중단: %s", btype, e)
    logger.info("끝. 이번 실행 호출 %d회", total_calls)
    return 0


def main(argv: list[str] | None = None) -> int:
    return run(argv, RENT_APIS, OUT_DIR, "국토부 전월세 실거래가 원본 다운로드")


if __name__ == "__main__":
    raise SystemExit(main())
