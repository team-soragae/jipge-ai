"""가정 질문("월급이 250이 되면 지원돼?") 처리. (Part: 에이전트 / 담당: 소민)

가정한 값으로 지원정책 자격을 다시 판정한다. 가정은 state에 저장하지 않는다(REQ-037, D-06).
원래 조건과의 비교는 Tool이 하고(정책 판정 명세 6.4절), 여기서는 값을 고르고 결과를 보여 준다.
소득·자산은 가정한 값도 카드와 답변에 적지 않는다(상태 설계서 2절 "소득·자산").
"""

from typing import Any

from app.agent.cards import FIELD_LABELS, POLICY_STATUS_LABELS
from app.agent.condition_text import describe_value
from app.agent.intent import Intent, Scope, SlotPath, TaskName, collect_slots

# 자격 판정에 쓰는 조건 중 채팅에서 뽑는 것. 예산·통근 같은 찾는 조건은 판정에 쓰지 않는다
SUPPOSABLE_PATHS = (
    SlotPath.INCOME_HOUSEHOLDMONTHLYKRW,
    SlotPath.ASSET_OWNSHOME,
    SlotPath.LEASE_SIGUNGUCODE,
    SlotPath.LEASE_DEPOSITKRW,
    SlotPath.LEASE_MONTHLYRENTKRW,
    SlotPath.LEASE_TENURETYPE,
    SlotPath.PERSON_LIVESWITHPARENTS,
    SlotPath.HOUSEHOLD_SIZE,
)
ASK_SUPPOSED_TEXT = (
    "어떤 조건이 어떻게 바뀌는지 알려 주시면 지원 결과가 달라지는지 확인해 볼게요.\n"
    "월 소득, 주택 보유 여부, 사는 구(서울), 지금 집 보증금과 월세를 바꿔 볼 수 있어요. "
    "예: '월 소득이 250만원이 되면 지원받을 수 있어?'"
)


def find_supposed(intent: Intent) -> dict[str, Any]:
    """가정한 조건을 {state 경로: 값}으로 모은다. 판정에 쓰는 조건이 없으면 빈 dict."""
    slots = collect_slots(intent.slots, Scope.WHAT_IF)
    districts = slots.get(SlotPath.REGION_SIGUNGUCODES, [])
    if SlotPath.LEASE_SIGUNGUCODE not in slots and len(districts) == 1:
        # "송파구로 이사 가면"의 구를 LLM은 희망 지역으로 뽑는다. 판정에는 사는 구가 필요하다
        slots[SlotPath.LEASE_SIGUNGUCODE] = districts[0]
    return {f"conditions.{path}": slots[path] for path in SUPPOSABLE_PATHS if path in slots}


def treat_as_what_if(intent: Intent) -> Intent:
    """가정한 조건이 있는데 실제 판정으로 분류했으면 가정 질문으로 바꾼다(치명 오류 C1).

    그대로 두면 가정을 빼고 판정한 결과를 가정에 대한 답처럼 보여 주게 된다.
    """
    if intent.task == TaskName.JUDGE_ELIGIBILITY and find_supposed(intent):
        return intent.model_copy(update={"task": TaskName.SIMULATE_ELIGIBILITY})
    return intent


def to_what_if_card(card: dict[str, Any], supposed: dict[str, Any]) -> dict[str, Any]:
    """정책 카드를 WhatIfResultCard로 바꾼다. 바꿔 본 조건을 더한다.

    [확인] assumptions 형식은 화면(jipge-frontend cardProps.ts WhatIfAssumption)의 제안을 따른다.
    """
    assumptions = [
        {
            "path": path,
            "label": FIELD_LABELS[path],
            "valueText": describe_value(path.removeprefix("conditions."), value),
        }
        for path, value in supposed.items()
    ]
    names = ", ".join(item["label"] for item in assumptions)
    return {
        **card,
        "type": "WhatIfResultCard",
        "props": {**card["props"], "assumptions": assumptions},
        "fallbackText": f"가정 결과({names} 변경): {card['fallbackText']}",
    }


def describe_what_if(result: dict[str, Any]) -> str:
    """원래 결과와 무엇이 달라졌는지 적는다. 비교는 Tool이 한 것을 그대로 쓴다."""
    policies = result["data"]["policies"]
    lines = [line for policy in policies for line in _describe_changes(policy)]
    undecided = any(policy["eligibility_status"] == "NEED_MORE_INFO" for policy in policies)
    if lines:
        text = "가정한 조건으로 다시 확인하니 결과가 달라져요.\n" + "\n".join(lines)
        if undecided:
            text += "\n아직 판정하지 못한 정책도 있어요. 카드에서 더 필요한 조건을 확인해 보세요."
    elif undecided:
        # "결과가 같아요"라고 하면 지원받을 수 있다는 말로 들린다
        text = (
            "아직 모르는 조건이 있어, 이렇게 바뀌면 지원 여부가 달라지는지 확인하지 못했어요. "
            "카드에서 더 필요한 조건을 확인해 보세요."
        )
    elif any(policy["what_if_changes"] for policy in policies):
        text = (
            "가정한 조건으로 다시 확인했어요. 지원 여부는 그대로이고, 일부 조건의 결과만 달라져요."
        )
    else:
        text = "가정한 조건으로 다시 확인해도 결과가 같아요."
    return f"{text}\n저장된 조건은 바꾸지 않았어요."


def _describe_changes(policy: dict[str, Any]) -> list[str]:
    """정책 하나의 지원 여부와 월 지원액 변화. 조건별 결과는 카드에서 본다."""
    changes = {change["kind"]: change for change in policy["what_if_changes"]}
    lines = []
    if status := changes.get("ELIGIBILITY_STATUS"):
        before, after = (POLICY_STATUS_LABELS[status[key]] for key in ("before", "after"))
        lines.append(f"- {policy['policy_name']}: {before} → {after}")
    benefit = changes.get("MONTHLY_BENEFIT")
    # 한쪽이 없으면 지원 여부가 바뀐 것이라 위 줄에 이미 나온다
    if benefit and None not in (benefit["before"], benefit["after"]):
        before, after = benefit["before"], benefit["after"]
        lines.append(f"- {policy['policy_name']}: 월 지원액 {before:,}원 → {after:,}원")
    return lines
