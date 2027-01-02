"""주거지원 정책 검색 · 자격 판정 비즈니스 로직. (담당: 용현)

`async def 함수명(req: 입력모델) -> 출력모델` 형태로 작성합니다. (app/tools/base.py 참고)
판정 계산은 engine.py가 하고, 여기서는 규칙 버전을 고르고 결과를 ToolResult 모양으로 옮긴다.
공고문 검색은 notice_search.py가 하고, 여기서는 질문 임베딩과 결과 모양을 맡는다.
"""

import asyncio
import logging
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import BadRequestError, ExternalAPIError
from app.core.llm_log import SearchHit, classify_error, record_call, record_search
from app.db.session import get_sessionmaker
from app.domains.policy.chunking import CHUNK_VERSION
from app.domains.policy.districts import SEOUL_DISTRICTS
from app.domains.policy.embedding import Embedder, make_embedder
from app.domains.policy.engine import judge_eligibility
from app.domains.policy.notice_list import build_notice_list, fetch_notice_rows
from app.domains.policy.notice_search import (
    Neighbors,
    PassageHit,
    fetch_neighbors,
    search_passages,
)
from app.domains.policy.rules import load_rule_set
from app.domains.policy.schemas import (
    NoticePassage,
    NoticeSearchOperation,
    NoticeSeverity,
    PolicyConditions,
    PolicyJudgeOutcome,
    PolicyJudgeRequest,
    PolicyJudgeResult,
    PolicySearchData,
    PolicySearchRequest,
    ResultBasis,
    ToolWarning,
)
from app.domains.policy.what_if import apply_overrides, attach_changes
from app.schemas import tool_result as common

logger = logging.getLogger(__name__)

# 명세 9·10절 reason code
NO_PASSAGE_CODE = "POLICY_NO_SUPPORTING_PASSAGE"
# 이 점수(1 - 코사인 거리) 미만 문단은 관련 없다고 보고 뺀다. 2027-01-01 측정(gemini-embedding-001):
# 자료에 없는 질문 8개의 1위 점수 0.56~0.695, 관련 질문 20개의 1위 0.75~0.81.
# 평가(Recall@5) 후 다시 정한다
MIN_PASSAGE_SCORE = 0.70
# 찾은 문단에 같은 조항의 앞뒤 문단을 붙인 글의 최대 길이. 청크 하나가 800자 이하라 2~3개 분량
CONTEXT_MAX_CHARS = 2000
NO_ACTIVE_NOTICE_CODE = "POLICY_NO_ACTIVE_NOTICE"
PREVIOUS_NOTICE_CODE = "POLICY_USING_PREVIOUS_NOTICE"

# What-if 결과 안내 (ai #55, REQ-037). 카드가 실제 조건 결과로 오해하지 않게 한다
WHAT_IF_WARNING = ToolWarning(
    code="POLICY_WHAT_IF_RESULT",
    severity=NoticeSeverity.INFO,
    message_key="policy.what_if_result",
    safe_message="가정한 조건으로 다시 판정한 결과예요. 저장된 조건은 바뀌지 않았어요.",
)


class InvalidDistrictCodeError(BadRequestError):
    """서울 25개 구 코드가 아닌 시군구 코드 (명세 10절)."""

    code = "POLICY_INVALID_DISTRICT_CODE"


async def policy_judge_eligibility(req: PolicyJudgeRequest) -> PolicyJudgeResult:
    """정책 자격을 판정한다 (명세 docs/tools/policy_judge_eligibility.md v0.2).

    DB·외부 API·LLM을 쓰지 않는다. 같은 입력·기준일·규칙 버전이면 결과가 같다.
    """
    ctx = req.execution_context
    try:
        rule_set = load_rule_set(ctx.rule_version)
    except LookupError as e:
        raise BadRequestError("정책 규칙 버전을 찾을 수 없습니다.") from e

    conditions = PolicyConditions(
        **{name: getattr(req, name) for name in PolicyConditions.model_fields}
    )

    def judge(c: PolicyConditions) -> PolicyJudgeOutcome:
        return judge_eligibility(
            c,
            evaluation_date=ctx.evaluation_date,
            policy_ids=req.policy_ids,
            rule_set=rule_set,
        )

    warnings: list[ToolWarning] = []
    if req.overrides is None:
        outcome = judge(conditions)
    else:
        # What-if (ai #55): 가정 조건으로 다시 판정하고 원래 결과와의 차이를 붙인다
        what_if = apply_overrides(conditions, req.overrides)
        outcome = attach_changes(judge(what_if), judge(conditions))
        warnings.append(WHAT_IF_WARNING)
        logger.info(
            "policy_judge what_if paths=%s policies=%d",
            sorted(req.overrides),
            len(outcome.data.policies),
        )
    return PolicyJudgeResult(
        status=outcome.status,
        data=outcome.data,
        missing_fields=outcome.missing_fields,
        warnings=warnings,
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

    원문 검색은 질문 1개를 Gemini로 임베딩한다(유료, 질문 1개에 1원 미만).
    """
    if req.operation is NoticeSearchOperation.LIST_NOTICES:
        async with get_sessionmaker()() as session:
            return await list_notices(req, session=session)

    if not get_settings().llm_on:
        raise ExternalAPIError("LLM 스위치가 꺼져 있어 공고문을 검색하지 않습니다.")
    try:
        embedder = make_embedder()
    except RuntimeError as e:
        raise ExternalAPIError("공고문 검색 설정이 없습니다.") from e
    async with get_sessionmaker()() as session:
        return await search_notice_passages(req, session=session, embedder=embedder)


def with_context(hit: PassageHit, near: Neighbors | None) -> tuple[str, set[int]]:
    """찾은 문단에 같은 조항의 뒤 문단, 그다음 앞 문단을 붙인다(CONTEXT_MAX_CHARS 안에서).

    표나 조건이 청크 경계에서 끊기면 기준 숫자가 바로 뒤 문단에 있는 경우가 많아 뒤를 먼저 붙인다.
    돌려주는 id 묶음은 실제로 글에 들어간 청크다.
    같은 글을 다른 순위에서 또 보여 주지 않으려고 쓴다.
    """
    parts, used = [hit.content], {hit.chunk_id}
    size = len(hit.content)
    if near and near.after and size + len(near.after) + 1 <= CONTEXT_MAX_CHARS:
        parts.append(near.after)
        used.add(hit.chunk_id + 1)
        size += len(near.after) + 1
    if near and near.before and size + len(near.before) + 1 <= CONTEXT_MAX_CHARS:
        parts.insert(0, near.before)
        used.add(hit.chunk_id - 1)
    return "\n".join(parts), used


async def search_notice_passages(
    req: PolicySearchRequest, *, session: AsyncSession, embedder: Embedder
) -> common.ToolResult[PolicySearchData]:
    """SEARCH_PASSAGES 본체. 테스트에서 세션·임베더를 주입한다.

    로그에 질문 원문을 남기지 않는다(명세 11절).
    """
    assert req.question is not None  # PolicySearchRequest 검증에서 보장
    started = perf_counter()
    tokens = error_type = None
    try:
        embedded = await embedder.embed([req.question], kind="query")
        tokens = embedded.total_tokens
    except asyncio.CancelledError:  # 부른 쪽의 시간 제한에 걸렸다
        error_type = "CANCELLED"
        raise
    except Exception as e:
        error_type = classify_error(e)
        raise ExternalAPIError("공고문 검색 질문을 처리하지 못했습니다.") from e
    finally:
        # 사용량을 턴 trace에 남긴다(ai #69). 질문 원문은 넘기지 않는다
        record_call(
            domain="policy",
            kind="EMBEDDING",
            operation="embed_question",
            model=embedder.model,
            latency_ms=round((perf_counter() - started) * 1000),
            usage={"input_tokens": tokens},
            input_chars=len(req.question),
            error_type=error_type,
            attempt=None,  # embed()가 안에서 재시도해 횟수를 모른다. 시간에는 대기도 들어 있다
        )

    hits = await search_passages(
        session,
        embedded.vectors[0],
        embedding_model=embedder.model,
        top_k=req.top_k,
        policy_ids=[p.value for p in req.policy_ids],
    )
    passages: list[NoticePassage] = []
    returned: set[int] = set()  # Tool이 돌려준 문단의 chunk_id
    try:
        relevant = [h for h in hits if h.score >= MIN_PASSAGE_SCORE]
        neighbors = await fetch_neighbors(session, relevant) if relevant else {}
        shown: set[int] = set()
        for h in relevant:
            if h.chunk_id in shown:  # 앞 순위 문단에 이미 붙어 나왔다
                continue
            content, used = with_context(h, neighbors.get(h.chunk_id))
            shown |= used
            returned.add(h.chunk_id)
            passages.append(
                NoticePassage(
                    chunk_id=str(h.chunk_id),
                    notice_id=h.notice_id,
                    notice_title=h.notice_title,
                    source_title=h.source_title,
                    page=h.page,
                    clause=h.clause,
                    content=content,
                    url=h.url,
                    score=round(h.score, 4),
                )
            )
    finally:
        # 점수로 거르기 전 결과를 남긴다. 걸러진 점수도 있어야 MIN_PASSAGE_SCORE를 다시 정한다.
        # 문단 위치는 LLM이 어떤 문단을 보고 답했는지 가르는 데 쓴다.
        # 앞뒤 문단을 붙이다 실패해도 남긴다
        record_search(
            domain="policy",
            operation="search_notices",
            scores=[h.score for h in hits],
            # chunk_id는 다시 적재하면 바뀌어 공고 ID를 남긴다
            source_ids=[h.notice_id for h in hits],
            hits=[
                SearchHit(
                    source_id=h.notice_id,
                    page=h.page,
                    clause=h.clause,
                    score=h.score,
                    returned=h.chunk_id in returned,
                )
                for h in hits
            ],
        )
    logger.info(
        "policy_search_notices operation=%s policy_filters=%d results=%d below_min=%d "
        "tokens=%s ms=%d",
        req.operation.value,
        len(req.policy_ids),
        len(passages),
        len(hits) - len(relevant),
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


def _district_names(codes: list[str]) -> list[str] | None:
    """시군구 코드를 중복 없이 구 이름으로 바꾼다(D-29). 비면 None(서울 전체)."""
    unique = list(dict.fromkeys(codes))
    invalid = [c for c in unique if c not in SEOUL_DISTRICTS]
    if invalid:
        raise InvalidDistrictCodeError(
            "서울 구 코드가 아닙니다.", detail={"district_codes": invalid}
        )
    return [SEOUL_DISTRICTS[c] for c in unique] or None


async def list_notices(
    req: PolicySearchRequest, *, session: AsyncSession
) -> common.ToolResult[PolicySearchData]:
    """LIST_NOTICES 본체 (REQ-028, D-29, D-31). 테스트에서 세션을 주입한다."""
    started = perf_counter()
    districts = _district_names(req.district_codes)
    today = req.execution_context.evaluation_date
    rows = await fetch_notice_rows(session, districts)
    outcome = build_notice_list(rows, districts, today)
    notices = outcome.notices
    logger.info(
        "policy_search_notices operation=%s districts=%d results=%d previous=%d ms=%d",
        req.operation.value,
        len(districts or []),
        len(notices),
        len(outcome.previous_for),
        (perf_counter() - started) * 1000,
    )

    warnings = []
    if outcome.previous_for:
        warnings.append(
            common.ToolWarning(
                code=PREVIOUS_NOTICE_CODE,
                severity=common.WarningSeverity.INFO,
                message_key="policy.using_previous_notice",
                safe_message=(
                    "모집 중인 공고가 없어 최근 공고와 다음 모집 예상 시기를 보여 드립니다."
                ),
            )
        )
    if [d for d in outcome.empty_for if d is not None] or not notices:
        warnings.append(
            common.ToolWarning(
                code=NO_ACTIVE_NOTICE_CODE,
                severity=common.WarningSeverity.INFO,
                message_key="policy.no_active_notice",
                safe_message="해당 지역의 공고를 찾지 못했습니다.",
            )
        )
    collected = [r.collected_at for r in rows if r.collected_at is not None]
    return common.ToolResult[PolicySearchData](
        status=common.ToolResultStatus.OK if notices else common.ToolResultStatus.NO_RESULT,
        data=PolicySearchData(notices=notices),
        missing_fields=[],
        warnings=warnings,
        assumptions=[],
        basis=common.ResultBasis(
            evaluation_date=today,
            sources=[
                common.SourceRef(
                    source_id=n.notice_id, title=n.title, url=n.url, as_of_date=n.notice_date
                )
                for n in notices
            ],
        ),
        rule_version=None,
        # 공고 snapshot: 가장 최근 수집 시각의 날짜 (명세 5절)
        data_version=f"notices:{max(collected):%Y-%m-%d}" if collected else None,
    )
