"""앞 카드에 이어서 한 말 처리. (Part: 에이전트 / 담당: 소민)

의도 분석은 이번 문장만 본다. 그래서 추천 뒤에 "월세는 60만원!"이라고 하면 작업을 못 정한다.
최근 대화의 마지막 카드가 지역추천이면 추천을 이어 간다. LLM을 더 부르지 않는다.
"""

from typing import Any

from app.agent.cards import MAX_FALLBACK_NOTICES
from app.agent.condition_text import describe_condition
from app.agent.conditions import choose_changes, sounds_hypothetical
from app.agent.intent import Intent, Scope, SlotPath, TaskName, classify_task, collect_slots

# 이 조건을 말했을 때만 이어 간다. 거래 유형은 넣지 않는다.
# "내일 전세 계약하는데 등기부에서 뭘 봐야 해?"에서도 뽑혀 엉뚱한 추천이 돌 수 있다
SEARCH_PATHS = (
    SlotPath.WORK_ADDRESS,
    SlotPath.COMMUTE_MAXMINUTES,
    SlotPath.BUDGET_DEPOSITMAXKRW,
    SlotPath.BUDGET_MONTHLYRENTMAXKRW,
)


SAME_NOTICES_TEXT = (
    "앞에서 보여 드린 공고와 같아요. 다른 구를 말씀해 주시면 그 구의 공고를 찾아볼게요."
)


def last_card(recent_messages: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """최근 대화(오래된 순)에서 마지막으로 보낸 카드. 없으면 None."""
    cards = [
        component
        for message in recent_messages or []
        for component in message.get("components") or []
    ]
    return cards[-1] if cards else None


def follows_region_card(recent_messages: list[dict[str, Any]] | None) -> bool:
    """카드를 보낸 마지막 답변에 지역추천이 있는지 본다. 추천과 공고를 함께 보냈을 수도 있다."""
    for message in reversed(recent_messages or []):
        types = [component["type"] for component in message.get("components") or []]
        if types:
            return "RegionRecommendationCard" in types
    return False


def repeats_notice_card(recent_messages: list[dict[str, Any]] | None, card: dict[str, Any]) -> bool:
    """ "비슷한 공고 더 찾아 줘"처럼 다시 찾았는데 바로 앞 카드와 같은 공고인지 본다.

    최근 대화에는 카드의 요약 문장만 있어 그것을 비교한다. 요약에 다 적지 못할 만큼 공고가
    많으면 같은지 알 수 없어 False다.
    """
    last = last_card(recent_messages)
    if last is None or card["type"] != "NoticeListCard" or last["type"] != card["type"]:
        return False
    if not 0 < len(card["props"]["notices"]) <= MAX_FALLBACK_NOTICES:
        return False
    return last.get("fallbackText") == card["fallbackText"]


def continue_region(intent: Intent) -> Intent:
    """작업을 못 정했지만 찾는 조건을 말했으면 지역추천으로 바꾼다. 지역추천 카드 뒤에만 부른다."""
    if intent.task is None and _search_conditions(intent, Scope.CONDITIONS):
        return intent.model_copy(update={"task": TaskName.RECOMMEND_REGIONS})
    return intent


def ask_if_change(text: str, intent: Intent) -> str | None:
    """ "통근 20분으로 바꾸면?"처럼 가정인지 변경인지 모르는 문장의 답변. 아니면 None.

    가정은 저장하지 않으므로(C3) 그대로 추천하면 예전 조건의 결과가 나온다. 추천하지 않고 묻는다.
    지역추천 카드 뒤에만 부른다. 지원정책 이야기면 묻지 않는다.
    """
    if intent.task not in (None, TaskName.RECOMMEND_REGIONS, TaskName.SIMULATE_ELIGIBILITY):
        return None
    if classify_task(text) == TaskName.JUDGE_ELIGIBILITY:
        return None
    supposed = _search_conditions(intent, Scope.WHAT_IF)
    real = _search_conditions(intent, Scope.CONDITIONS)
    if not supposed and not (real and sounds_hypothetical(text)):
        return None
    names = ", ".join(describe_condition(p, v) for p, v in {**real, **supposed}.items())
    return (
        "조건을 바꾸시려는 건지 확실하지 않아 아직 저장하지 않았어요.\n"
        f"바꿔서 다시 찾으려면 '{names} 조건으로 지역 추천해줘'라고 말씀해 주세요."
    )


def explain_unused_rent(text: str, intent: Intent, state: dict[str, Any]) -> str | None:
    """전세로만 찾는 중에 월세 상한을 말했으면 추천에 쓰지 않았다고 알린다. 아니면 None.

    월세로 바꾸려는지 둘 다 보려는지 알 수 없어 거래 유형은 바꾸지 않는다. state는 합친 뒤의 값이다.
    """
    if intent.task != TaskName.RECOMMEND_REGIONS:
        return None
    if SlotPath.BUDGET_MONTHLYRENTMAXKRW not in choose_changes(text, intent):
        return None
    housing = (state.get("conditions") or {}).get("housing") or {}
    if housing.get("rentTypes") != ["JEONSE"]:
        return None
    return "지금은 전세로 찾고 있어요. 월세로 찾으려면 '월세로 추천해줘'라고 말씀해 주세요."


def _search_conditions(intent: Intent, scope: Scope) -> dict[SlotPath, Any]:
    slots = collect_slots(intent.slots, scope)
    return {path: value for path, value in slots.items() if path in SEARCH_PATHS}
