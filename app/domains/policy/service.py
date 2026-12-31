"""주거지원 정책 검색 · 자격 판정 비즈니스 로직. (담당: 용현)

`async def 함수명(req: 입력모델) -> 출력모델` 형태로 작성합니다. (app/tools/base.py 참고)
판정 계산은 engine.py가 하고, 여기서는 규칙 버전을 고르고 결과를 ToolResult 모양으로 옮긴다.
공고문 검색은 notice_search.py가 하고, 여기서는 질문 임베딩과 결과 모양을 맡는다.
"""

import logging
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ExternalAPIError
from app.db.session import get_sessionmaker
from app.domains.policy.chunking import CHUNK_VERSION
from app.domains.policy.embedding import Embedder, EmbeddingProvider, make_embedder
from app.domains.policy.engine import judge_eligibility
from app.domains.policy.notice_search import search_passages
from app.domains.policy.rules import load_rule_set
from app.domains.policy.schemas import (
    NoticePassage,
    NoticeSearchOperation,
    PolicyConditions,
    PolicyJudgeRequest,
    PolicyJudgeResult,
    PolicySearchData,
    PolicySearchRequest,
    ResultBasis,
)
from app.schemas import tool_result as common

logger = logging.getLogger(__name__)

# 근거 문단이 없을 때 (명세 9절 reason code)
NO_PASSAGE_CODE = "POLICY_NO_SUPPORTING_PASSAGE"


async def policy_judge_eligibility(req: PolicyJudgeRequest) -> PolicyJudgeResult:
    """정책 자격을 판정한다 (명세 docs/tools/policy_judge_eligibility.md v0.2).

    DB·외부 API·LLM을 쓰지 않는다. 같은 입력·기준일·규칙 버전이면 결과가 같다.
    """
    if req.overrides is not None:
        raise BadRequestError("What-if 판정은 아직 지원하지 않습니다.")

    ctx = req.execution_context
    try:
        rule_set = load_rule_set(ctx.rule_version)
    except LookupError as e:
        raise BadRequestError("정책 규칙 버전을 찾을 수 없습니다.") from e

    conditions = PolicyConditions(
        **{name: getattr(req, name) for name in PolicyConditions.model_fields}
    )
    outcome = judge_eligibility(
        conditions,
        evaluation_date=ctx.evaluation_date,
        policy_ids=req.policy_ids,
        rule_set=rule_set,
    )
    return PolicyJudgeResult(
        status=outcome.status,
        data=outcome.data,
        missing_fields=outcome.missing_fields,
        warnings=[],
        assumptions=outcome.assumptions,
        basis=ResultBasis(
            evaluation_date=outcome.evaluation_date,
            sources=outcome.sources,
            calculation_codes=outcome.calculation_codes,
        ),
        rule_version=outcome.rule_version,
        data_version=None,  # 공고 snapshot은 ai #54에서 정한다(공통 계약: 버전 데이터 없으면 null)
    )


async def policy_search_notices(req: PolicySearchRequest) -> common.ToolResult[PolicySearchData]:
    """공고 목록 조회·공고문 원문 검색 (명세 docs/tools/policy_search_notices.md).

    원문 검색은 질문 1개를 OpenAI로 임베딩한다(유료, 질문 1개에 1원 미만).
    """
    if req.operation is NoticeSearchOperation.LIST_NOTICES:
        raise BadRequestError("공고 목록 조회는 아직 지원하지 않습니다.")  # ai #54

    try:
        embedder = make_embedder(EmbeddingProvider.OPENAI)
    except RuntimeError as e:
        raise ExternalAPIError("공고문 검색 설정이 없습니다.") from e
    async with get_sessionmaker()() as session:
        return await search_notice_passages(req, session=session, embedder=embedder)


async def search_notice_passages(
    req: PolicySearchRequest, *, session: AsyncSession, embedder: Embedder
) -> common.ToolResult[PolicySearchData]:
    """SEARCH_PASSAGES 본체. 테스트에서 세션·임베더를 주입한다.

    로그에 질문 원문을 남기지 않는다(명세 11절).
    """
    assert req.question is not None  # PolicySearchRequest 검증에서 보장
    started = perf_counter()
    try:
        embedded = await embedder.embed([req.question], kind="query")
    except Exception as e:
        raise ExternalAPIError("공고문 검색 질문을 처리하지 못했습니다.") from e

    hits = await search_passages(
        session,
        embedded.vectors[0],
        embedding_model=embedder.model,
        top_k=req.top_k,
        policy_ids=[p.value for p in req.policy_ids],
    )
    passages = [
        NoticePassage(
            chunk_id=str(h.chunk_id),
            notice_id=h.notice_id,
            notice_title=h.notice_title,
            source_title=h.source_title,
            page=h.page,
            clause=h.clause,
            content=h.content,
            url=h.url,
            score=round(h.score, 4),
        )
        for h in hits
    ]
    logger.info(
        "policy_search_notices operation=%s policy_filters=%d results=%d tokens=%s ms=%d",
        req.operation.value,
        len(req.policy_ids),
        len(passages),
        embedded.total_tokens,
        (perf_counter() - started) * 1000,
    )

    warnings = []
    if not passages:
        warnings.append(
            common.ToolWarning(
                code=NO_PASSAGE_CODE,
                severity=common.WarningSeverity.INFO,
                message_key="policy.no_supporting_passage",
                safe_message="공고문에서 관련 내용을 찾지 못했습니다.",
            )
        )
    return common.ToolResult[PolicySearchData](
        status=common.ToolResultStatus.OK if passages else common.ToolResultStatus.NO_RESULT,
        data=PolicySearchData(passages=passages),
        missing_fields=[],
        warnings=warnings,
        assumptions=[],
        basis=common.ResultBasis(
            evaluation_date=req.execution_context.evaluation_date,
            sources=[
                common.SourceRef(
                    source_id=p.notice_id,
                    title=p.source_title,
                    url=p.url,
                    page=p.page,
                    article=p.clause,
                    chunk_id=p.chunk_id,
                )
                for p in passages
            ],
        ),
        rule_version=None,
        data_version=f"{CHUNK_VERSION}:{embedder.model}",
    )
