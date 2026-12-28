"""contract 도메인 DB 모델. (담당: 화영)

`app.db.base.Base`를 상속해 정의하며, 테이블 이름은 `contract_` 접두사를 붙입니다.
사용자 데이터(프로필, 대화 기록, 분석 결과)는 jipge-backend 소관이므로 저장하지 않습니다.

모델을 추가·변경한 뒤: uv run alembic revision --autogenerate -m "<변경 내용>"
"""

from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, Date, DateTime, Identity, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# 법령 임베딩. 질문 30개 비교에서 Recall@5 목표(0.9)를 넘은 모델이다(#67).
# 바꾸면 차원을 고치고 전체를 다시 임베딩한다.
EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 1536


class ContractLawChunk(Base):
    """법령 조항과 임베딩을 저장하는 테이블. 조항 하나가 한 행이다. (설계서 10.2절)

    질문과 뜻이 가까운 조항을 찾을 때 쓴다.

    118행뿐이라 벡터 인덱스(HNSW)를 두지 않는다. 전부 비교해도 빠르고, 인덱스는 근사 검색이라
    정답 조항을 놓칠 수 있다.
    """

    __tablename__ = "contract_law_chunks"
    __table_args__ = (UniqueConstraint("law_code", "article"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    law_code: Mapped[str] = mapped_column(String(30))  # 검색 범위를 고를 때 쓰는 코드
    law_name: Mapped[str] = mapped_column(String(100))
    article: Mapped[str] = mapped_column(String(20))  # 예: 제3조의2
    title: Mapped[str] = mapped_column(String(100))
    content: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(String(500))
    effective_date: Mapped[date] = mapped_column(Date)  # 법령 시행일
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
