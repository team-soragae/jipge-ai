"""What-if 재판정. (ai #55, REQ-037, D-06, 담당: 용현)

가정값(`overrides`)을 원래 조건에 덮어써 다시 판정하고, 원래 결과와 달라진 점을 정책별
`what_if_changes`로 모은다(명세 docs/tools/policy_judge_eligibility.md 5절 7번).

- 원래 조건(요청 객체)은 바꾸지 않는다. 입력 모델이 frozen이고 사본만 만든다.
- 프로필·세션 state는 Agent가 관리한다. 이 모듈은 state를 읽거나 쓰지 않는다.
- 달라진 점에는 판정 결과(상태·조건 결과·월 지원액)만 담는다. 소득·재산 같은 입력 원값은
  넣지 않는다(명세 7절: 소득·재산 원값 LLM·Card 제외).
"""

import re
from typing import Any

from pydantic import ValidationError

from app.core.exceptions import BadRequestError
from app.domains.policy.engine import Path
from app.domains.policy.schemas import (
    PolicyConditions,
    PolicyEligibility,
    PolicyJudgeOutcome,
    WhatIfChange,
    WhatIfChangeKind,
)


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


# 가정으로 바꿀 수 있는 state 경로 → (PolicyConditions 묶음, 필드). 판정에 쓰는 경로 전체
OVERRIDABLE_PATHS: dict[str, tuple[str, str]] = {
    value: (_snake(value.split(".")[1]), _snake(value.split(".")[2]))
    for name, value in vars(Path).items()
    if not name.startswith("_") and isinstance(value, str) and value.startswith("conditions.")
}
_PATH_BY_FIELD = {v: k for k, v in OVERRIDABLE_PATHS.items()}


class EmptyOverridesError(BadRequestError):
    code = "POLICY_EMPTY_OVERRIDES"
    message = "가정으로 바꿀 조건이 없습니다."


class InvalidOverridePathError(BadRequestError):
    code = "POLICY_INVALID_OVERRIDE_PATH"
    message = "가정으로 바꿀 수 없는 조건입니다."


class InvalidOverrideValueError(BadRequestError):
    code = "POLICY_INVALID_OVERRIDE_VALUE"
    message = "가정한 조건 값이 올바르지 않습니다."


def apply_overrides(conditions: PolicyConditions, overrides: dict[str, Any]) -> PolicyConditions:
    """원래 조건에 가정값을 덮어쓴 새 조건. 원래 조건은 그대로 둔다.

    오류 detail에는 경로만 담고 값은 담지 않는다(소득 등 민감값이 로그에 남지 않게).
    """
    if not overrides:
        raise EmptyOverridesError()
    unknown = sorted(p for p in overrides if p not in OVERRIDABLE_PATHS)
    if unknown:
        raise InvalidOverridePathError(detail={"paths": unknown})

    data = conditions.model_dump()
    for path, value in overrides.items():
        group, field = OVERRIDABLE_PATHS[path]
        data[group][field] = value
    try:
        return PolicyConditions.model_validate(data)
    except ValidationError as e:
        bad = sorted(
            {
                _PATH_BY_FIELD.get(tuple(map(str, err["loc"][:2])), "conditions")
                for err in e.errors()
            }
        )
        raise InvalidOverrideValueError(detail={"paths": bad}) from None


def policy_changes(before: PolicyEligibility, after: PolicyEligibility) -> list[WhatIfChange]:
    """한 정책의 원래 결과(before)와 가정 결과(after) 차이. 같으면 []."""
    changes: list[WhatIfChange] = []
    if before.eligibility_status != after.eligibility_status:
        changes.append(
            WhatIfChange(
                kind=WhatIfChangeKind.ELIGIBILITY_STATUS,
                before=before.eligibility_status.value,
                after=after.eligibility_status.value,
            )
        )

    old = {c.condition_id: c.result for c in before.conditions}
    new = {c.condition_id: c.result for c in after.conditions}
    for condition_id in [*old, *(c for c in new if c not in old)]:
        if old.get(condition_id) != new.get(condition_id):
            b, a = old.get(condition_id), new.get(condition_id)
            changes.append(
                WhatIfChange(
                    kind=WhatIfChangeKind.CONDITION_RESULT,
                    condition_id=condition_id,
                    before=None if b is None else b.value,
                    after=None if a is None else a.value,
                )
            )

    b_amount = before.benefit.monthly_amount_krw if before.benefit else None
    a_amount = after.benefit.monthly_amount_krw if after.benefit else None
    if b_amount != a_amount:
        changes.append(
            WhatIfChange(kind=WhatIfChangeKind.MONTHLY_BENEFIT, before=b_amount, after=a_amount)
        )
    return changes


def attach_changes(what_if: PolicyJudgeOutcome, base: PolicyJudgeOutcome) -> PolicyJudgeOutcome:
    """가정 결과의 정책마다 원래 결과와의 차이를 붙인다. 같은 정책 목록으로 판정한 두 결과다."""
    base_by_id = {p.policy_id: p for p in base.data.policies}
    policies = [
        p.model_copy(update={"what_if_changes": policy_changes(base_by_id[p.policy_id], p)})
        for p in what_if.data.policies
    ]
    data = what_if.data.model_copy(update={"policies": policies})
    return what_if.model_copy(update={"data": data})
