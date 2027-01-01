"""대화 조건 저장. (Part: 에이전트 / 담당: 소민)

LLM이 뽑은 조건 중 저장할 것을 고르고, 저장된 조건과 합친다.
가정("월급이 오르면?")은 저장하지 않는다. 저장하면 다음 판정이 틀어진다(REQ-020).
"""

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from app.agent.intent import Intent, Scope, SlotPath, TaskName, collect_slots

# 띄어쓰기 없이 적는다. "월세 48이면 지원 대상이야?"처럼 실제 조건에도 쓰는 "~이면"은 넣지 않는다
HYPOTHETICAL_WORDS = (
    "만약",
    "만일",
    "치면",
    "가정하",
    "된다면",
    "되면",
    "오르면",
    "늘어나면",
    "줄어들면",
    "바꾸면",
)


# 실제 조건을 저장하는 Task. docs/agent/task-catalog.md "상태 변경" 열과 같다
TASKS_SAVING_CONDITIONS = (TaskName.RECOMMEND_REGIONS, TaskName.JUDGE_ELIGIBILITY)


def conditions_for_tool(state: dict[str, Any], intent: Intent) -> dict[str, Any]:
    """Tool 입력을 만들 조건. 보통은 저장된 조건이다. 아래 두 작업만 다르다.

    - 공고 찾기: 이번 문장에서 말한 구만 쓴다. 저장된 구를 쓰면 사용자가 모르는 사이에 좁혀진다.
    - 가정 질문: "지금 210인데 260이 되면"의 210을 비교 기준에 합친다. 저장하지는 않는다.
    """
    if intent.task == TaskName.SIMULATE_ELIGIBILITY:
        spoken = collect_slots(intent.slots, Scope.CONDITIONS)
        return merge_conditions(state.get("conditions") or {}, spoken)
    if intent.task != TaskName.FIND_NOTICES:
        return state.get("conditions") or {}
    path = SlotPath.REGION_SIGUNGUCODES
    codes = collect_slots(intent.slots, Scope.CONDITIONS).get(path)
    return merge_conditions({}, {path: codes}) if codes else {}


def sounds_hypothetical(text: str) -> bool:
    """문장에 가정하는 말이 있는지 본다."""
    normalized = text.replace(" ", "")
    return any(word in normalized for word in HYPOTHETICAL_WORDS)


def choose_changes(text: str, intent: Intent) -> dict[SlotPath, Any]:
    """이번 문장에서 저장할 조건을 고른다. 저장할 것이 없으면 빈 dict."""
    if intent.task not in TASKS_SAVING_CONDITIONS or sounds_hypothetical(text):
        return {}
    return collect_slots(intent.slots, Scope.CONDITIONS)


def choose_unsure(text: str, intent: Intent) -> dict[SlotPath, Any]:
    """가정하는 말이 있어 저장하지 않았지만, LLM은 실제 조건으로 뽑은 것. 사용자에게 묻는다."""
    if intent.task in TASKS_SAVING_CONDITIONS and sounds_hypothetical(text):
        return collect_slots(intent.slots, Scope.CONDITIONS)
    return {}


def only_new(conditions: dict[str, Any], changes: dict[SlotPath, Any]) -> dict[SlotPath, Any]:
    """이미 저장된 값과 다른 것만 남긴다. 같은 조건을 다시 말하면 바뀐 것이 아니다."""
    return {
        path: value
        for path, value in changes.items()
        if merge_conditions(conditions, {path: value}) != conditions
    }


def update_state(state: dict[str, Any], text: str, intent: Intent) -> dict[str, Any]:
    """완료 보고에 넣을 state를 만든다. 저장할 조건이 없으면 받은 state를 그대로 돌려준다.

    conditions만 바꾼다. 버전은 Spring이 conditions를 비교해 올린다(상태 설계서 4.1절).
    """
    changes = choose_changes(text, intent)
    if not changes:
        return state
    # conditions는 아직 없거나 null일 수 있다
    return {**state, "conditions": merge_conditions(state.get("conditions") or {}, changes)}


def apply_start_conditions(state: dict[str, Any], submitted: dict[str, Any]) -> dict[str, Any]:
    """새 대화 시작 카드의 조건을 state에 합친다. submitted는 {경로: 값}이고 null은 "지움"이다.

    원래 없던 조건의 null은 넣지 않는다. 넣으면 조건이 그대로인데 Spring이 버전을 올린다.
    """
    conditions = state.get("conditions") or {}
    changes = {path: value for path, value in submitted.items() if _read(conditions, path) != value}
    if not changes:
        return state
    return {**state, "conditions": merge_conditions(conditions, changes)}


def _read(conditions: dict[str, Any], path: str) -> Any | None:
    """`budget.depositMaxKrw` 같은 경로의 값을 읽는다. 없으면 None."""
    value: Any = conditions
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def drop_conditions(intent: Intent, paths: list[str]) -> Intent:
    """Tool이 받지 못한 조건을 뺀다. paths는 state 경로다. 나머지 조건은 그대로 저장한다."""
    slots = [slot for slot in intent.slots if f"conditions.{slot.path}" not in paths]
    return intent.model_copy(update={"slots": slots})


def merge_conditions(conditions: dict[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """저장된 조건에 바뀐 것만 덮어쓴다. 나머지는 그대로 두고, 받은 dict는 고치지 않는다."""
    merged = deepcopy(conditions)
    for path, value in changes.items():
        *parents, last = path.split(".")
        target = merged
        for key in parents:
            if target.get(key) is None:  # 아직 받지 않은 조건은 키가 없거나 null이다
                target[key] = {}
            target = target[key]
        target[last] = value
    return merged
