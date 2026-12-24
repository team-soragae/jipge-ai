"""주거지원 정책 검색 · 자격 판정 비즈니스 로직. (담당: 용현)

`async def 함수명(req: 입력모델) -> 출력모델` 형태로 작성합니다. (app/tools/base.py 참고)
판정 계산은 engine.py가 하고, 여기서는 규칙 버전을 고르고 결과를 ToolResult 모양으로 옮긴다.
"""

from app.core.exceptions import BadRequestError
from app.domains.policy.engine import judge_eligibility
from app.domains.policy.rules import load_rule_set
from app.domains.policy.schemas import (
    PolicyConditions,
    PolicyJudgeRequest,
    PolicyJudgeResult,
    ResultBasis,
)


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
