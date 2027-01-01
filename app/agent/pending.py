"""부족한 조건을 물어본 뒤, 답을 받으면 하던 작업을 이어 간다. (Part: 에이전트 / 담당: 소민)

의도 분석은 이번 문장만 본다. 그래서 "30분"이라고만 답하면 작업을 못 정한다.
물어볼 때 작업과 조건 경로를 state.pendingQuestion에 남기고, 다음 턴에서 꺼내 쓴다.
"""

from typing import Any

from app.agent.intent import Intent, Scope, TaskName, collect_slots


def make_pending(task: TaskName, missing_paths: list[str]) -> dict[str, Any]:
    """state.pendingQuestion에 넣을 값을 만든다. missing_paths는 `conditions.`로 시작한다."""
    # {"task": ..., "paths": ...}를 돌려준다
    # 거래 유형을 물으면 "월세 50만원"처럼 월세 상한으로 답하기도 한다
    if "conditions.housing.rentTypes" in missing_paths:
        missing_paths = [*missing_paths, "conditions.budget.monthlyRentMaxKrw"]
    return {"task": task.value, "paths": missing_paths}


def resume_task(intent: Intent, pending: dict[str, Any] | None) -> Intent:
    """작업을 못 정했지만 물어본 조건에 답했으면, 물어본 작업으로 바꾼다."""
    # 이어 갈 필요가 없는 두 경우는 intent를 그대로 돌려준다
    if pending is None or intent.task is not None:
        return intent
    # 이번 문장의 실제 조건을 모은다 (가정은 빼고)
    answered = collect_slots(intent.slots, Scope.CONDITIONS)
    # 그중 물어본 경로가 하나라도 있는지 본다 (경로 모양 맞추기)
    has_answer = any(f"conditions.{path}" in pending["paths"] for path in answered)
    # 있으면 작업만 바꾼 새 Intent, 없으면 그대로
    if has_answer:
        return intent.model_copy(update={"task": TaskName(pending["task"])})
    return intent
