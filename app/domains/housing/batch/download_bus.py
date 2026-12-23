"""서울 버스 노선·정류소 원본 다운로드. (ai #40, 담당: 혜빈)

서울시 노선정보조회 서비스(ws.bus.go.kr/api/rest/busRouteInfo)의 응답 JSON을 그대로
data/raw/bus/<YYYYMM>/에 저장한다. 응답 해석과 CSV 만들기는 build_bus_network가 한다.

- 노선 목록: getBusRouteList를 검색어 "0"~"9"로 10번 불러 합친다.
  검색어는 노선 번호의 일부와 맞는 노선을 돌려주고, 서울 노선 번호에는 숫자가 들어 있다.
- 정류소 목록: 노선마다 getStaionByRoute를 1번 부른다. (포털 기능 이름은 getStaionsByRouteList)
  서울 출퇴근 노선(간선·지선·마을·광역·순환)만 받는다. 경기·인천·공항·심야·관광 버스는 뺀다.
- 하루 호출 한도는 1,000건(개발계정)이다. 이미 받은 파일은 건너뛰므로,
  한도에 걸리면 다음 날 다시 실행해서 이어 받는다.
- 달이 바뀌면 새 폴더에 처음부터 받는다(월 1회 갱신).

실행 예:
    uv run python -m app.domains.housing.batch.download_bus
    uv run python -m app.domains.housing.batch.download_bus --limit 3   # 노선 3개만 시험
"""

import argparse
import json
import logging
import time
from datetime import date
from pathlib import Path

import httpx

from app.core.logging import setup_logging
from app.domains.housing.config import get_housing_settings

logger = logging.getLogger(__name__)

BASE_URL = "http://ws.bus.go.kr/api/rest/busRouteInfo"
SEARCH_TERMS = tuple("0123456789")
TIMEOUT_SEC = 10
SLEEP_SEC = 0.1  # 초당 30건 한도보다 넉넉히 쉰다
OK_CODE = "0"
NO_RESULT_CODE = "4"
# 받을 노선 유형(routeType): 마을 2, 간선 3, 지선 4, 순환 5, 광역 6
# 빼는 유형: 공항 1, 인천 7, 경기 8, 관광 10, 심야 15
COMMUTE_ROUTE_TYPES = frozenset({"2", "3", "4", "5", "6"})

OUT_DIR = Path("data/raw/bus")


class StopDownload(Exception):
    """더 받으면 안 되는 오류(호출 한도 초과, 인증키 오류 등)."""


def parse_response(text: str) -> list[dict]:
    """응답에서 itemList를 꺼낸다. 결과 없음은 빈 목록, 그 밖의 오류는 StopDownload."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        # 한도 초과·인증키 오류는 공공데이터포털이 XML로 돌려준다. 앞부분만 남긴다
        raise StopDownload(f"JSON이 아닌 응답: {text[:200]!r}") from None
    header = payload.get("msgHeader") or {}
    code = str(header.get("headerCd", "")).strip()
    if code == NO_RESULT_CODE:
        return []
    if code != OK_CODE:
        raise StopDownload(f"headerCd={code} {header.get('headerMsg', '')}")
    items = (payload.get("msgBody") or {}).get("itemList") or []
    return items if isinstance(items, list) else [items]


def fetch(client: httpx.Client, operation: str, key: str, params: dict[str, str]) -> str:
    """한 번 부른다. 연결 실패·서버 오류는 1번 다시 시도한다."""
    query = {"serviceKey": key, "resultType": "json", **params}
    for attempt in (1, 2):
        try:
            resp = client.get(f"{BASE_URL}/{operation}", params=query)
        except httpx.TransportError as e:
            # 예외 메시지에는 인증키가 든 주소가 있으므로 예외 종류만 남긴다
            logger.warning("%s 연결 실패(%s) %d/2", operation, type(e).__name__, attempt)
            time.sleep(2)
            continue
        if resp.status_code >= 500:
            logger.warning("%s 서버 오류 HTTP %d %d/2", operation, resp.status_code, attempt)
            time.sleep(2)
            continue
        if resp.status_code != 200:
            raise StopDownload(f"HTTP {resp.status_code} {resp.text[:100]!r}")
        return resp.text
    raise StopDownload(f"{operation} 두 번 모두 실패")


def save_if_ok(path: Path, text: str) -> list[dict]:
    """정상 응답일 때만 저장한다. 오류 응답을 저장하면 다음 실행 때 건너뛰게 되기 때문이다."""
    items = parse_response(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return items


def is_commute_route(item: dict) -> bool:
    return str(item.get("routeType", "")).strip() in COMMUTE_ROUTE_TYPES


def download_route_list(client: httpx.Client, key: str, month_dir: Path) -> tuple[list[dict], int]:
    """노선 목록을 받아 노선 ID로 합친다. (전체 노선 목록, 이번 호출 수)"""
    routes: dict[str, dict] = {}
    calls = 0
    for term in SEARCH_TERMS:
        path = month_dir / "route_list" / f"{term}.json"
        if path.exists():
            items = parse_response(path.read_text(encoding="utf-8"))
        else:
            items = save_if_ok(path, fetch(client, "getBusRouteList", key, {"strSrch": term}))
            calls += 1
            time.sleep(SLEEP_SEC)
        for item in items:
            routes.setdefault(str(item["busRouteId"]), item)
    return [routes[route_id] for route_id in sorted(routes)], calls


def download_stations(
    client: httpx.Client, key: str, month_dir: Path, route_ids: list[str], max_calls: int
) -> int:
    """노선마다 정류소 목록을 받는다. 이번 호출 수를 돌려준다."""
    calls = 0
    for route_id in route_ids:
        path = month_dir / "stations" / f"{route_id}.json"
        if path.exists():
            continue
        if calls >= max_calls:
            logger.info("이번 실행 호출 한도(%d)에 닿아 멈춤. 다시 실행하면 이어 받음", max_calls)
            break
        save_if_ok(path, fetch(client, "getStaionByRoute", key, {"busRouteId": route_id}))
        calls += 1
        time.sleep(SLEEP_SEC)
    return calls


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="서울 버스 노선·정류소 원본 다운로드")
    parser.add_argument("--month", default=date.today().strftime("%Y%m"), help="저장 폴더 YYYYMM")
    parser.add_argument("--limit", type=int, help="정류소 목록을 받을 노선 수 (시험용)")
    parser.add_argument(
        "--max-calls", type=int, default=980, help="정류소 목록 호출 수 상한 (기본 980)"
    )
    args = parser.parse_args(argv)

    setup_logging()
    # httpx는 INFO 로그에 요청 주소(인증키 포함)를 남기므로 WARNING으로 올린다
    logging.getLogger("httpx").setLevel(logging.WARNING)

    secret = get_housing_settings().data_go_kr_api_key
    if secret is None:
        logger.error(".env에 HOUSING_DATA_GO_KR_API_KEY가 없습니다.")
        return 1
    key = secret.get_secret_value()

    month_dir = OUT_DIR / args.month
    with httpx.Client(timeout=TIMEOUT_SEC) as client:
        try:
            routes, list_calls = download_route_list(client, key, month_dir)
            commute = [r for r in routes if is_commute_route(r)]
            route_ids = [str(r["busRouteId"]) for r in commute][: args.limit]
            station_calls = download_stations(client, key, month_dir, route_ids, args.max_calls)
        except StopDownload as e:
            logger.error("중단: %s", e)
            return 1

    saved = len(list((month_dir / "stations").glob("*.json")))
    logger.info(
        "노선 %d개 중 출퇴근 노선 %d개, 정류소 목록 %d개 받음 (이번 실행 호출 %d회)",
        len(routes),
        len(commute),
        saved,
        list_calls + station_calls,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
