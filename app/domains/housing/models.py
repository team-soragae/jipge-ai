"""housing 도메인 DB 모델. (담당: 혜빈)

`app.db.base.Base`를 상속해 정의합니다. 테이블 이름은 테이블 정의서 v2.0 이름을 그대로 씁니다.
(접두사 없음, 12/16 소민과 합의)
사용자 데이터(프로필, 대화 기록, 분석 결과)는 jipge-backend 소관이므로 저장하지 않습니다.

- 금액: 만원 단위 정수, 컬럼 이름 끝 `_manwon`
- 일시: TIMESTAMPTZ (UTC 저장)
- 값이 정해진 컬럼은 DB CHECK 제약으로 막고, 코드에서는 아래 StrEnum을 씁니다.
  data_sync_logs.dataset은 정책·공고 배치도 값을 더하므로 CHECK를 두지 않습니다.

모델을 추가·변경한 뒤: uv run alembic revision --autogenerate -m "<변경 내용>"
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import DB_SCHEMA, Base


class PriceLevel(StrEnum):
    """시세 집계 단위. 동 거래가 5건 미만이면 GU."""

    DONG = "DONG"
    GU = "GU"


class BuildingType(StrEnum):
    APT = "APT"
    ROW_HOUSE = "ROW_HOUSE"
    OFFICETEL = "OFFICETEL"
    DETACHED = "DETACHED"


class AreaBand(StrEnum):
    """전용면적 구간(㎡)."""

    UNDER_20 = "UNDER_20"
    A20_40 = "A20_40"
    A40_60 = "A40_60"
    OVER_60 = "OVER_60"


class RentType(StrEnum):
    JEONSE = "JEONSE"
    MONTHLY = "MONTHLY"


class TransitMode(StrEnum):
    SUBWAY = "SUBWAY"
    BUS = "BUS"


class TriggerType(StrEnum):
    SCHEDULE = "SCHEDULE"
    MANUAL = "MANUAL"


class SyncStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


def check_in(column: str, values: type[StrEnum]) -> CheckConstraint:
    """`column IN (...)` CHECK 제약. 이름은 ck_<테이블>_<컬럼>이 됩니다."""
    allowed = ", ".join(f"'{v.value}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


class RegionDong(Base):
    """추천 대상 서울 법정동과 생활 지표 점수. (테이블 정의서 14)"""

    __tablename__ = "region_dongs"
    __table_args__ = (Index("ix_region_dongs_gu_code", "gu_code"),)

    bjd_code: Mapped[str] = mapped_column(CHAR(10), primary_key=True)
    gu_code: Mapped[str] = mapped_column(CHAR(5))
    gu_name: Mapped[str] = mapped_column(String(20))
    dong_name: Mapped[str] = mapped_column(String(30))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    # 매핑된 행정동 코드. 여러 개면 지표 평균
    adm_codes: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # 매핑된 행정동 이름(예: 신림동 → ["낙성대동", "서원동", ...]).
    # 사용자가 직장 위치를 행정동 이름("역삼1동")으로 말해도 법정동을 찾기 위해 둔다 (ai #41)
    adm_names: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # 0~100 점수: SAFETY, CONVENIENCE, PARK
    factor_scores: Mapped[dict[str, float]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    factor_base_date: Mapped[date | None] = mapped_column(Date)
    # 최근 2년 신규 거래가 0건인 동은 FALSE (시세 배치가 매일 갱신)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class MarketPriceStat(Base):
    """전월세 시세 통계. 실거래 원천에서 일 1회 다시 계산. (테이블 정의서 15)

    중앙값·백분위는 반올림(0.5 올림)한 정수입니다. Python round()는 쓰지 않습니다.
    """

    __tablename__ = "market_price_stats"
    __table_args__ = (
        UniqueConstraint(
            "level",
            "region_code",
            "building_type",
            "area_band",
            "rent_type",
            "period_end",
            name="uq_market_price_stats_lookup",
        ),
        check_in("level", PriceLevel),
        check_in("building_type", BuildingType),
        check_in("area_band", AreaBand),
        check_in("rent_type", RentType),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    level: Mapped[str] = mapped_column(String(5))
    # DONG이면 bjd_code, GU면 gu_code
    region_code: Mapped[str] = mapped_column(String(10))
    building_type: Mapped[str] = mapped_column(String(20))
    area_band: Mapped[str] = mapped_column(String(10))
    rent_type: Mapped[str] = mapped_column(String(10))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    sample_count: Mapped[int] = mapped_column(Integer)
    median_deposit_manwon: Mapped[int] = mapped_column(Integer)
    # 전세는 0
    median_rent_manwon: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    p25_deposit_manwon: Mapped[int | None] = mapped_column(Integer)
    p75_deposit_manwon: Mapped[int | None] = mapped_column(Integer)
    p25_rent_manwon: Mapped[int | None] = mapped_column(Integer)
    p75_rent_manwon: Mapped[int | None] = mapped_column(Integer)
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SaleTransaction(Base):
    """매매 실거래. 혜빈 배치가 일 1회 적재, 위험분석(화영)은 조회만 합니다. (테이블 정의서 16)"""

    __tablename__ = "sale_transactions"
    __table_args__ = (check_in("building_type", BuildingType),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    bjd_code: Mapped[str] = mapped_column(
        CHAR(10), ForeignKey(f"{DB_SCHEMA}.region_dongs.bjd_code")
    )
    building_type: Mapped[str] = mapped_column(String(20))
    building_name: Mapped[str | None] = mapped_column(String(100))
    # 같은 건물 판별. 단독·다가구는 원본에서 가려져 비어 있음
    jibun: Mapped[str | None] = mapped_column(String(20))
    # ㎡. 단독·다가구는 연면적
    exclusive_area: Mapped[Decimal] = mapped_column(Numeric(7, 2))
    floor: Mapped[int | None] = mapped_column(Integer)
    price_manwon: Mapped[int] = mapped_column(Integer)
    deal_date: Mapped[date] = mapped_column(Date)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# 같은 건물 거래 조회, 같은 동·유형 최근 거래 조회. bjd_code가 앞이라 FK 인덱스 역할도 합니다.
Index("ix_sale_transactions_bjd_code_jibun", SaleTransaction.bjd_code, SaleTransaction.jibun)
Index(
    "ix_sale_transactions_bjd_code_type_deal_date",
    SaleTransaction.bjd_code,
    SaleTransaction.building_type,
    SaleTransaction.deal_date.desc(),
)


class BaseRate(Base):
    """기준 금리(한국은행 정기예금 평균 금리), 월 1회. (테이블 정의서 17)"""

    __tablename__ = "base_rates"

    # YYYY-MM
    base_month: Mapped[str] = mapped_column(CHAR(7), primary_key=True)
    # 연 %
    rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    source: Mapped[str] = mapped_column(String(100))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DataSyncLog(Base):
    """데이터 갱신 기록. "OO일 기준" 표시와 관리자 데이터 갱신에 씁니다. (테이블 정의서 20)"""

    __tablename__ = "data_sync_logs"
    __table_args__ = (
        Index("ix_data_sync_logs_dataset", "dataset"),
        check_in("trigger_type", TriggerType),
        check_in("status", SyncStatus),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # RENT_TRADE, SALE_TRADE, BASE_RATE, NOTICE, REGION_FACTOR, POLICY_RULE, TRANSIT_NETWORK
    dataset: Mapped[str] = mapped_column(String(30))
    trigger_type: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), server_default=text("'RUNNING'"))
    data_base_date: Mapped[date | None] = mapped_column(Date)
    row_count: Mapped[int | None] = mapped_column(Integer)
    # 실패 사유
    message: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TransitLine(Base):
    """통근 계산용 지하철·버스 노선. (테이블 정의서 21)

    월 1회 transit_lines·transit_stops·transit_links를 한 트랜잭션에서 함께 바꿔 넣습니다.
    """

    __tablename__ = "transit_lines"
    __table_args__ = (check_in("mode", TransitMode),)

    # 지하철 "SUBWAY:2호선", 버스 "BUS:<노선 ID>"
    line_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    mode: Mapped[str] = mapped_column(String(10))
    # 예: 2호선, 272
    line_name: Mapped[str] = mapped_column(String(50))
    # 배차간격(분). 버스만. 첫 대기 = 배차간격 ÷ 2, 없으면 3분
    headway_min: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TransitStop(Base):
    """통근 계산용 지하철역·버스 정류소. 서울 경계 안만 넣습니다. (테이블 정의서 22)"""

    __tablename__ = "transit_stops"
    __table_args__ = (check_in("mode", TransitMode),)

    # 지하철 "SUBWAY:<역사마스터 지하철역ID>", 버스 "BUS:<정류소 ID>"
    stop_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    mode: Mapped[str] = mapped_column(String(10))
    stop_name: Mapped[str] = mapped_column(String(50))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))


class TransitLink(Base):
    """노선 위에서 이웃한 두 역·정류소 사이 구간. 방향이 있습니다. (테이블 정의서 23)

    지하철은 양방향 두 행을 넣습니다(6호선 응암 순환만 한 방향).
    걷기·환승 구간은 저장하지 않고 통근을 계산할 때 좌표로 만듭니다.
    """

    __tablename__ = "transit_links"
    __table_args__ = (
        UniqueConstraint(
            "line_id", "from_stop_id", "to_stop_id", name="uq_transit_links_line_from_to"
        ),
        # line_id FK는 위 UNIQUE의 첫 컬럼이라 따로 인덱스를 두지 않습니다.
        Index("ix_transit_links_from_stop_id", "from_stop_id"),
        Index("ix_transit_links_to_stop_id", "to_stop_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    line_id: Mapped[str] = mapped_column(
        String(20), ForeignKey(f"{DB_SCHEMA}.transit_lines.line_id")
    )
    from_stop_id: Mapped[str] = mapped_column(
        String(20), ForeignKey(f"{DB_SCHEMA}.transit_stops.stop_id")
    )
    to_stop_id: Mapped[str] = mapped_column(
        String(20), ForeignKey(f"{DB_SCHEMA}.transit_stops.stop_id")
    )
    # 운행 시간(분). 정차 시간은 빼고, 계산할 때 30초씩 더합니다.
    minutes: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    distance_m: Mapped[int | None] = mapped_column(Integer)
    # TRUE면 거리 ÷ 평균 속도로 추정한 시간
    is_estimated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
