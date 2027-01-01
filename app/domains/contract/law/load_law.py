"""법령 조항을 임베딩해 contract_law_chunks 테이블에 넣는다. (담당: 화영)

law_chunks.json 전체를 임베딩한 뒤, 한 트랜잭션에서 기존 행을 지우고 다시 넣는다.
중간에 실패하면 지우기도 취소되어 이전 데이터가 그대로 남는다.

실행 (jipge-infra DB가 켜져 있고 `uv run alembic upgrade head`가 끝난 상태,
CONTRACT_GOOGLE_API_KEY 필요):
    uv run python -m app.domains.contract.law.load_law
"""

import asyncio
import json
import logging
from datetime import date
from typing import Any

import httpx
from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.logging import setup_logging
from app.db.session import dispose_engine, get_engine
from app.domains.contract.law.embedding import embed_documents
from app.domains.contract.law.split_law import OUTPUT
from app.domains.contract.models import EMBEDDING_MODEL, ContractLawChunk

logger = logging.getLogger(__name__)

LAW_CODES = {
    "주택임대차보호법": "HOUSING_LEASE_ACT",
    "주택임대차보호법 시행령": "HOUSING_LEASE_DECREE",
    "민법": "CIVIL_ACT",
    "신탁법": "TRUST_ACT",
}


def build_rows(chunks: list[dict[str, Any]], vectors: list[list[float]]) -> list[dict[str, Any]]:
    """
    chunks: JSON에서 읽어온 법령 조항 데이터
    vectors: 각 법령 조항을 임베딩한 벡터 데이터

    최종적으로 DB에 삽입할 수 있는 딕셔너리 리스트를 반환
    """
    return [
        {
            "law_code": LAW_CODES[c["law_name"]],
            "law_name": c["law_name"],
            "article": c["article"],
            "title": c["title"],
            "content": c["text"],
            "url": c["url"],
            "effective_date": date.fromisoformat(c["effective_date"]),
            "embedding": vector,
            "embedding_model": EMBEDDING_MODEL,
        }
        for c, vector in zip(chunks, vectors, strict=True)
    ]


async def replace_chunks(conn: AsyncConnection, rows: list[dict[str, Any]]) -> None:
    """DB에 기존 법령 데이터를 삭제하고 새로운 데이터를 삽입"""
    await conn.execute(delete(ContractLawChunk))
    await conn.execute(insert(ContractLawChunk), rows)


async def main() -> None:
    # OUTPUT에 지정된 경로의 JSON 파일을 UTF-8 인코딩으로 읽고,
    # JSON 데이터를 Python 객체(리스트와 딕셔너리)로 변환
    chunks = json.loads(OUTPUT.read_text(encoding="utf-8"))
    async with httpx.AsyncClient() as client:
        # 각 법령 조항의 embed_text만 추출하여 리스트로 만들고,
        # Gemini 임베딩 API에 전달하여 각 텍스트를 벡터로 변환
        vectors = await embed_documents([c["embed_text"] for c in chunks], client=client)
    try:
        # DB 연결 및 트랜잭션을 시작하고,
        # build_rows()로 법령 데이터와 임베딩 벡터를 DB 저장 형식으로 가공한 뒤,
        # replace_chunks()를 통해 기존 데이터를 삭제하고 새로운 데이터로 교체
        # 작업이 모두 성공하면 커밋하고, 중간에 오류가 발생하면 롤백
        async with get_engine().begin() as conn:
            await replace_chunks(conn, build_rows(chunks, vectors))
    finally:
        # DB 작업의 성공 여부와 관계없이 DB 엔진과 연결 자원을 정리
        await dispose_engine()
    logger.info("법령 조항 %d개를 저장했습니다.", len(chunks))


if __name__ == "__main__":
    setup_logging()
    # 비동기 함수 main()을 실행하는 진입점
    asyncio.run(main())
