"""질문과 관련된 법령 조항을 찾는다. (ai #67, 담당: 화영)

Tool 명세: docs/tools/contract_search_law.md. 검색 범위와 개수: OCR·위험분석 설계서 10.2절

    ① 질문 임베딩   embed_question   질문 → 숫자 1536개 (Gemini)
    ② 조항 찾기     find_passages    뜻이 가까운 순서로 5개 (contract_law_chunks)

법령 원문과 출처만 돌려준다. 답변 문장은 Agent가 만든다.
질문에 주소나 이름이 섞일 수 있어 질문 원문을 로그와 오류 메시지에 남기지 않는다(NFR-017).
"""

import logging
from datetime import date, timedelta, timezone

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.exceptions import ExternalAPIError
from app.core.llm_log import record_search
from app.domains.contract.law.embedding import EmbeddingError, embed_query
from app.domains.contract.models import EMBEDDING_MODEL, ContractLawChunk
from app.schemas.tool_result import ResultBasis, SourceRef, ToolResult, ToolResultStatus

logger = logging.getLogger(__name__)

# 유사도가 높은 법령 조항 상위 TOP_K개 반환
TOP_K = 5
KST = timezone(timedelta(hours=9))
QUESTION_MAX_LENGTH = 500


class _Input(BaseModel):
    # 입력값 검증
    # 정의되지 않은 입력 필드 허용X
    # 문자열 앞뒤 공백 제거
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ExecutionContext(_Input):
    """Runtime이 넣는 실행 기준(공통 계약 5절). LLM이 만들지 않는다."""

    evaluation_date: date = Field(description="검색 기준일")
    rule_version: str | None = Field(default=None, description="규칙을 쓰지 않아 null")
    data_version: str | None = Field(default=None, description="null이면 저장된 법령")


class LawSearchRequest(_Input):
    question: str = Field(
        min_length=1,
        max_length=QUESTION_MAX_LENGTH,
        description=(
            "법령에서 찾을 쟁점을 앞 대화 없이도 뜻이 통하게 쓴 질문. "
            "근저당이 있음, 계약이 끝남 같은 상황은 넣고, "
            "주소·사람 이름·금액 같은 개인정보는 넣지 않는다. "
            "예: 근저당이 있는 집에서 임차인이 보증금을 먼저 돌려받을 수 있는지"
        ),
    )
    execution_context: ExecutionContext


class LawPassage(BaseModel):
    """법령 조항 하나. text는 원문 그대로다."""

    chunk_id: str  # 예: HOUSING_LEASE_ACT:제3조의2. 법령을 다시 저장해도 바뀌지 않는다
    law_code: str
    law_name: str
    article: str
    title: str
    text: str
    url: str
    effective_date: date  # 시행일
    score: float  # 질문과 가까운 정도(1에 가까울수록 가깝다). 카드와 LLM에는 보내지 않는다


class LawSearchData(BaseModel):
    passages: list[LawPassage]  # 가까운 순서


LawSearchResult = ToolResult[LawSearchData]


class LawSearchUnavailableError(ExternalAPIError):
    """법령을 검색할 수 없음. message는 사용자에게 보일 수 있어 원인은 로그에만 남긴다."""

    message = "지금은 관련 법령을 찾을 수 없어요. 잠시 후 다시 시도해 주세요."


async def embed_question(client: httpx.AsyncClient, question: str) -> list[float]:
    """질문을 임베딩한다. 실패하면 사용자에게 보여도 되는 오류로 바꾼다."""
    try:
        return await embed_query(question, client=client)
    except EmbeddingError as e:
        logger.error("법령 질문 임베딩 실패: %s", e)
        raise LawSearchUnavailableError from None


async def find_passages(
    conn: AsyncConnection, vector: list[float], evaluation_date: date
) -> LawSearchResult:
    """질문 벡터와 가까운 조항 5개를 찾아 ToolResult로 만든다.

    conn: 데이터베이스에 연결된 객체
    vector: 사용자의 질문을 임베딩한 벡터
    evaluation_date: 법령을 평가할 기준 날짜
    """
    # 코사인 거리 계산
    # DB에 저장된 법령 조항의 임베딩 벡터와 질문 벡터 사이의 코사인 거리를 계산
    distance = ContractLawChunk.embedding.cosine_distance(vector)
    query = (
        select(
            ContractLawChunk.law_code,
            ContractLawChunk.law_name,
            ContractLawChunk.article,
            ContractLawChunk.title,
            ContractLawChunk.content,
            ContractLawChunk.url,
            ContractLawChunk.effective_date,
            ContractLawChunk.created_at,
            distance.label("distance"),  # 계산한 코사인 거리에 별칭 지정
        )
        # 다른 모델로 만든 벡터와는 거리를 비교할 수 없다
        .where(ContractLawChunk.embedding_model == EMBEDDING_MODEL)
        .order_by(distance, ContractLawChunk.id)
        .limit(TOP_K)
    )
    # 데이터베이스 쿼리 실행 요청하여 조회된 모든 행을 가져온다
    rows = (await conn.execute(query)).all()
    if not rows:
        # 법령을 저장하지 않은 서버다. "관련 법령이 없다"고 답하면 안 되므로 오류로 알린다
        logger.error("저장된 법령이 없습니다. load_law를 실행하세요.")
        raise LawSearchUnavailableError

    # 쿼리 실행 결과를 LawPassage 객체 리스트로 변환
    passages = [
        LawPassage(
            chunk_id=f"{row.law_code}:{row.article}",
            law_code=row.law_code,
            law_name=row.law_name,
            article=row.article,
            title=row.title,
            text=row.content,
            url=row.url,
            effective_date=row.effective_date,
            score=1 - row.distance,
        )
        for row in rows
    ]
    # 검색 품질을 턴 trace에 남긴다(ai #69). 조항 원문은 넘기지 않는다
    record_search(
        domain="contract",
        operation="search_law",
        scores=[p.score for p in passages],
        source_ids=[p.chunk_id for p in passages],
    )
    return LawSearchResult(
        # 검색 작업의 성공 여부
        status=ToolResultStatus.OK,
        # 실제 검색 결과 데이터
        # LawSearchData 안에 검색된 법령 조항 리스트를 담는다
        data=LawSearchData(passages=passages),
        # 검색에 필요한 정보 중 누락된 항목
        missing_fields=[],
        # 검색 과정에서 발생한 경고 사항
        warnings=[],
        # 검색 과정에서 적용한 가정 사항
        assumptions=[],
        # 검색 결과의 법령 근거 및 출처 정보
        basis=ResultBasis(
            # 법령을 판단할 기준 날짜
            evaluation_date=evaluation_date,
            # 검색된 각 법령 조항의 출처 정보를 생성
            sources=[
                SourceRef(
                    source_id=p.law_code,
                    title=p.law_name,
                    url=p.url,
                    as_of_date=p.effective_date,
                    article=p.article,
                    chunk_id=p.chunk_id,
                )
                for p in passages
            ],
        ),
        # 법령 판단 규칙의 버전 (현재 지정하지 않음)
        rule_version=None,
        # 법령 데이터가 DB에 적재된 날짜를 기반으로 데이터 버전 생성
        # 첫 번째 검색 결과의 저장 날짜를 한국 시간으로 변환하여 사용
        # load_law가 전체를 한 번에 바꿔 넣어 저장한 날이 모두 같다
        data_version=f"law:{rows[0].created_at.astimezone(KST).date()}",
    )
