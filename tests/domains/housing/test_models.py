"""housing 테이블 구조 검사. DB 없이 실행합니다. (테이블 정의서 v2.0)"""

from sqlalchemy import CheckConstraint, Table, UniqueConstraint

from app.db.base import DB_SCHEMA
from app.db.models import metadata
from app.domains.housing.batch.parse_rent import AREA_BANDS, BUILDING_TYPES
from app.domains.housing.models import AreaBand, BuildingType, RentType

HOUSING_TABLES = (
    "region_dongs",
    "market_price_stats",
    "sale_transactions",
    "base_rates",
    "data_sync_logs",
)


def table(name: str) -> Table:
    return metadata.tables[f"{DB_SCHEMA}.{name}"]


def checks(name: str) -> dict[str, str]:
    """CHECK 제약 이름 → 조건 문자열."""
    return {
        str(c.name): str(c.sqltext)
        for c in table(name).constraints
        if isinstance(c, CheckConstraint)
    }


def test_housing_tables_are_registered_without_prefix() -> None:
    for name in HOUSING_TABLES:
        assert f"{DB_SCHEMA}.{name}" in metadata.tables


def test_enum_values_match_batch() -> None:
    """배치가 만드는 값과 DB CHECK 값이 같아야 적재가 실패하지 않습니다."""
    assert tuple(BuildingType) == BUILDING_TYPES
    assert [band for _, band in AREA_BANDS] + ["OVER_60"] == list(AreaBand)
    assert list(RentType) == ["JEONSE", "MONTHLY"]


def test_check_constraints() -> None:
    assert set(checks("market_price_stats")) == {
        "ck_market_price_stats_level",
        "ck_market_price_stats_building_type",
        "ck_market_price_stats_area_band",
        "ck_market_price_stats_rent_type",
    }
    assert set(checks("sale_transactions")) == {"ck_sale_transactions_building_type"}
    assert set(checks("data_sync_logs")) == {
        "ck_data_sync_logs_trigger_type",
        "ck_data_sync_logs_status",
    }
    for value in BuildingType:
        assert f"'{value}'" in checks("sale_transactions")["ck_sale_transactions_building_type"]


def test_dataset_has_no_check() -> None:
    """dataset 값은 통근 작업(#40)에서 정하므로 CHECK가 없어야 합니다."""
    assert not any("dataset" in sql for sql in checks("data_sync_logs").values())


def test_market_price_stats_unique_key() -> None:
    uniques = [
        c for c in table("market_price_stats").constraints if isinstance(c, UniqueConstraint)
    ]
    assert [c.name for c in uniques[0].columns] == [
        "level",
        "region_code",
        "building_type",
        "area_band",
        "rent_type",
        "period_end",
    ]
