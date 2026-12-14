"""모든 ORM 모델의 Base."""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

DB_SCHEMA = "jipge_ai"

# 제약조건 이름 규칙: Alembic 자동 생성 시 이름이 일정하게 만들어져 diff가 안정적입니다.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """테이블 이름은 도메인 접두사를 붙입니다. (예: policy_documents, housing_regions)"""

    metadata = MetaData(schema=DB_SCHEMA, naming_convention=NAMING_CONVENTION)
