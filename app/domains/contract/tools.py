"""계약 서류 OCR · 위험 분석 Agent Tool 목록. (담당: 화영)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
Tool 함수는 인자가 입력 모델 하나여야 해서, 여기서 HTTP 클라이언트와 DB 연결을 열어 넘긴다.
"""

import logging

import httpx
from langchain_core.tools import BaseTool
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine
from app.domains.contract.law.search import (
    LawSearchRequest,
    LawSearchResult,
    LawSearchUnavailableError,
    embed_question,
    find_passages,
)
from app.tools.base import Domain, make_tool

logger = logging.getLogger(__name__)


async def contract_search_law(req: LawSearchRequest) -> LawSearchResult:
    """질문과 관련된 법령 조항을 찾는다. 임베딩을 기다리는 동안 DB 연결을 잡아 두지 않는다.

    임베딩 API의 응답을 기다리는 동안 DB 연결을 점유하지 않고 DB 연결을 효율적으로 사용
    """
    async with httpx.AsyncClient() as client:
        # 질문을 임베딩 벡터로 변환
        vector = await embed_question(client, req.question)
    try:
        # DB 연결
        async with get_engine().connect() as conn:
            # 질문 답변 근거로 쓰일 조항을 찾아 반환
            return await find_passages(conn, vector, req.execution_context.evaluation_date)
    except (SQLAlchemyError, OSError) as e:
        # 오류 문구에 SQL이 들어 있어 종류만 남긴다
        logger.error("법령 검색 DB 오류: %s", type(e).__name__)
        raise LawSearchUnavailableError from None


# Agent가 사용할 Tool 목록
TOOLS: list[BaseTool] = [
    make_tool(
        contract_search_law,
        name="contract_search_law",
        description=(
            "위험분석 보고서 질문과 관련된 임대차 법령 조항을 찾습니다. "
            "주택임대차보호법·시행령, 민법(전세권·저당권), 신탁법의 원문과 출처를 "
            "최대 5개 돌려줍니다. 법률 판단이나 계약 여부는 답하지 않습니다."
        ),
        # Tool의 업무 영역을 계약(CONTRACT)으로 지정
        domain=Domain.CONTRACT,
    ),
]
