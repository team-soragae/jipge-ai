"""policy 도메인 DB 모델. (담당: 용현)

`app.db.base.Base`를 상속해 정의합니다. 테이블 이름은 테이블 정의서 v2.1 18·19절 그대로 씁니다.
사용자 데이터(프로필, 대화 기록, 분석 결과)는 jipge-backend 소관이므로 저장하지 않습니다.
판정 규칙·중위소득은 테이블이 아니라 `rules/` YAML(rule_version)로 둡니다.

- 일시: TIMESTAMPTZ (UTC 저장)
- 값이 정해진 컬럼은 DB CHECK 제약으로 막고, 코드에서는 StrEnum을 씁니다.

모델을 추가·변경한 뒤: uv run alembic revision --autogenerate -m "<변경 내용>"
"""

from datetime import date, datetime
from enum import StrEnum

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import DB_SCHEMA, Base
from app.domains.policy.schemas import ApplicationStatus

# 공고문 임베딩 (테이블 정의서 19절). 팀 공통으로 Gemini를 쓴다(계약 도메인과 같은 모델·차원).
# 바꾸면 차원을 고치고 전체를 다시 임베딩한다.
EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 1536


class NoticeProvider(StrEnum):
    """공고 기관."""

    MOLIT = "MOLIT"
    SEOUL = "SEOUL"
    SH = "SH"
    LH = "LH"


def _check_in(column: str, values: type[StrEnum]) -> CheckConstraint:
    """`column IN (...)` CHECK 제약. 이름은 ck_<테이블>_<컬럼>이 됩니다."""
    allowed = ", ".join(f"'{v.value}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


# 서울주거포털 안내 페이지 행의 notice_id 접두사. 근거 검색에만 쓰고 공고 목록에서는 뺀다 (ai #52)
GUIDE_NOTICE_PREFIX = "GUIDE_"


class PolicyNotice(Base):
    """정책·공공임대 공고. (테이블 정의서 18)"""

    __tablename__ = "policy_notices"
    __table_args__ = (
        Index("ix_policy_notices_policy_id", "policy_id"),
        # district 단독 인덱스는 이 복합 인덱스의 첫 컬럼이라 따로 두지 않습니다.
        Index("ix_policy_notices_district_status_end", "district", "apply_status", "apply_end"),
        _check_in("provider", NoticeProvider),
        _check_in("apply_status", ApplicationStatus),
    )

    notice_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    # 판정 규칙의 PolicyId. NULL이면 판정 미지원 공고
    policy_id: Mapped[str | None] = mapped_column(String(50))
    provider: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(200))
    # 구 이름. NULL이면 서울 전체
    district: Mapped[str | None] = mapped_column(String(20))
    notice_date: Mapped[date] = mapped_column(Date)
    notice_year: Mapped[int] = mapped_column(Integer)
    apply_start: Mapped[date | None] = mapped_column(Date)
    apply_end: Mapped[date | None] = mapped_column(Date)
    apply_status: Mapped[str] = mapped_column(String(20))
    url: Mapped[str] = mapped_column(String(500))
    required_docs: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PolicyNoticeChunk(Base):
    """공고문 청크와 임베딩. 근거 표시에 공고명·페이지·조항을 씁니다. (테이블 정의서 19)"""

    __tablename__ = "policy_notice_chunks"
    __table_args__ = (
        Index("ix_policy_notice_chunks_notice_id", "notice_id"),
        Index(
            "ix_policy_notice_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    notice_id: Mapped[str] = mapped_column(
        String(50), ForeignKey(f"{DB_SCHEMA}.policy_notices.notice_id", ondelete="CASCADE")
    )
    source_title: Mapped[str] = mapped_column(String(200))
    page: Mapped[int | None] = mapped_column(Integer)
    # 조항(예: 제3조 2항)
    clause: Mapped[str | None] = mapped_column(String(50))
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
