"""통근 시간 계산 확인용 명령. (ai #40, 담당: 혜빈)

직장 좌표를 넣으면 DB의 노선 지도로 서울 법정동 전부까지의 통근 시간을 계산해 보여 준다.
보정(설계서 4.4 보완 ①) 때 지도 앱 시간과 비교하는 데 쓴다. 입력 좌표와 결과는 저장하지 않는다.

실행 예 (서울시청 근처):
    uv run python -m app.domains.housing.batch.check_commute --lat 37.5663 --lng 126.9779
    uv run python -m app.domains.housing.batch.check_commute --lat 37.5663 --lng 126.9779 \\
        --dong 청량리동
"""

import argparse
import asyncio
import logging
import time

from sqlalchemy import select

from app.core.logging import setup_logging
from app.db.session import dispose_engine, get_engine
from app.domains.housing.commute import commute_minutes, load_graph
from app.domains.housing.models import RegionDong

logger = logging.getLogger(__name__)


async def _main(lat: float, lng: float, dongs: list[str], top: int) -> int:
    try:
        async with get_engine().connect() as conn:
            started = time.perf_counter()
            graph, places = await load_graph(conn)
            loaded = time.perf_counter()
            names = {
                r.bjd_code: f"{r.gu_name} {r.dong_name}"
                for r in await conn.execute(
                    select(RegionDong.bjd_code, RegionDong.gu_name, RegionDong.dong_name)
                )
            }
    finally:
        await dispose_engine()

    minutes = await asyncio.to_thread(commute_minutes, graph, places, lat, lng)
    done = time.perf_counter()
    logger.info(
        "동 %d개 계산 (지도 준비 %.1f초, 계산 %.1f초)",
        len(minutes),
        loaded - started,
        done - loaded,
    )

    ranked = sorted(minutes.items(), key=lambda item: (item[1], item[0]))
    if dongs:
        ranked = [item for item in ranked if any(d in names[item[0]] for d in dongs)]
    else:
        ranked = ranked[:top]
    for code, value in ranked:
        print(f"{value:4d}분  {names[code]} ({code})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="통근 시간 계산 확인")
    parser.add_argument("--lat", type=float, required=True, help="직장 위도")
    parser.add_argument("--lng", type=float, required=True, help="직장 경도")
    parser.add_argument("--dong", nargs="+", default=[], help="볼 동 이름 (일부만 써도 됨)")
    parser.add_argument("--top", type=int, default=20, help="가까운 순으로 볼 동 수 (기본 20)")
    args = parser.parse_args(argv)
    setup_logging()
    return asyncio.run(_main(args.lat, args.lng, args.dong, args.top))


if __name__ == "__main__":
    raise SystemExit(main())
