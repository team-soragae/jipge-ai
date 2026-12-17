"""국토부 매매 실거래가 원본 다운로드. (ai #36, 담당: 혜빈)

전월세(download_rent)와 같은 방식으로 서울 25개 구 × 주택 유형 4종 × 최근 N개월의 응답 XML을
그대로 data/raw/trade/에 저장한다. 받은 달 건너뛰기, 최근 2개월 다시 받기, 호출 제한 처리도 같다.
응답 해석은 하지 않는다.

실행 예:
    uv run python -m app.domains.housing.batch.download_trade
    uv run python -m app.domains.housing.batch.download_trade --types APT --gu 11440 --months 1
"""

from pathlib import Path

from app.domains.housing.batch.download_rent import run

# 주택 유형 → (서비스 이름, 오퍼레이션 이름). 연립다세대만 이름 끝에 2가 붙는다.
TRADE_APIS: dict[str, tuple[str, str]] = {
    "APT": ("RTMSDataSvcAptTrade", "getRTMSDataSvcAptTrade"),
    "ROW_HOUSE": ("RTMSDataSvcRHTrade2", "getRTMSDataSvcRHTrade2"),
    "OFFICETEL": ("RTMSDataSvcOffiTrade", "getRTMSDataSvcOffiTrade"),
    "DETACHED": ("RTMSDataSvcSHTrade", "getRTMSDataSvcSHTrade"),
}
OUT_DIR = Path("data/raw/trade")


def main(argv: list[str] | None = None) -> int:
    return run(argv, TRADE_APIS, OUT_DIR, "국토부 매매 실거래가 원본 다운로드")


if __name__ == "__main__":
    raise SystemExit(main())
