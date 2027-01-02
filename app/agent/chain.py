"""한 문장에서 함께 요청한 작업을 잇는다. (Part: 에이전트 / 담당: 소민)

지금은 지역추천 → 공고 찾기만 잇는다(REQ-022, REQ-028). 추천한 동네의 구로 공고를 찾으므로
추천이 먼저다. 순서는 LLM이 아니라 여기서 정한다.
나머지 조합은 실행하지 않고, 하지 않은 일을 답변에 적는다.
"""

from typing import Any

from app.agent.condition_text import SIGUNGU_NAMES
from app.agent.intent import Intent, Scope, SlotPath, TaskName, collect_slots

NOTICES_FAILED_TEXT = (
    "지역추천은 완료했지만 공고는 찾지 못했어요. 잠시 후 구 이름을 넣어 "
    "'강서구 공고 찾아줘'처럼 다시 말씀해 주세요."
)
NO_REGION_TEXT = "추천할 동네가 없어 공고는 찾지 않았어요."
WAIT_REGION_TEXT = (
    "공고는 아직 찾지 않았어요. 추천이 나온 뒤 '강서구 공고 찾아줘'처럼 "
    "구 이름을 넣어 말씀해 주세요."
)
# 실행하지 않은 작업을 알릴 때 쓰는 (이름, 다시 말할 예시)
TASK_GUIDES = {
    TaskName.RECOMMEND_REGIONS: ("지역 추천", "동네 추천해줘"),
    TaskName.JUDGE_ELIGIBILITY: ("지원정책 자격 확인", "받을 수 있는 지원정책 알려줘"),
    TaskName.SIMULATE_ELIGIBILITY: (
        "조건을 바꾼 자격 확인",
        "월 소득이 250만원이 되면 지원받을 수 있어?",
    ),
    TaskName.FIND_NOTICES: ("공고 찾기", "강서구 공고 찾아줘"),
    TaskName.SEARCH_NOTICE_TEXT: ("공고 내용 확인", "행복주택 공고의 신청 자격 알려줘"),
    TaskName.START_RISK_ANALYSIS: ("등기부 위험분석", "등기부 위험분석 해줘"),
    TaskName.ASK_RISK_REPORT: ("위험분석 결과 설명", "위험분석 결과 설명해줘"),
}


def order_tasks(intent: Intent) -> Intent:
    """추천과 공고를 함께 요청했으면 추천을 먼저 하게 바꾼다. 겹친 작업은 하나만 남긴다."""
    tasks = list(dict.fromkeys(t for t in [intent.task, *intent.extra_tasks] if t is not None))
    if not tasks:
        return intent
    if TaskName.FIND_NOTICES in tasks and TaskName.RECOMMEND_REGIONS in tasks:
        tasks.remove(TaskName.RECOMMEND_REGIONS)
        tasks.insert(0, TaskName.RECOMMEND_REGIONS)
    return intent.model_copy(update={"task": tasks[0], "extra_tasks": tasks[1:]})


def wants_region_notices(intent: Intent) -> bool:
    """추천한 동네의 공고까지 찾아야 하는지 본다. order_tasks를 거친 의도를 받는다."""
    return intent.task == TaskName.RECOMMEND_REGIONS and TaskName.FIND_NOTICES in intent.extra_tasks


def choose_districts(intent: Intent, regions: list[dict[str, Any]]) -> list[str]:
    """공고를 찾을 구 코드. 이번 문장에서 구를 말했으면 그 구, 아니면 추천한 동네의 구다."""
    spoken = collect_slots(intent.slots, Scope.CONDITIONS).get(SlotPath.REGION_SIGUNGUCODES)
    return spoken or list(dict.fromkeys(region["sigungu_code"] for region in regions))


def describe_districts(codes: list[str]) -> str:
    """어느 구에서 공고를 찾았는지 알린다."""
    return f"{'·'.join(SIGUNGU_NAMES[code] for code in codes)}의 공고도 찾아봤어요."


def explain_not_done(intent: Intent) -> str | None:
    """함께 요청했지만 실행하지 않은 작업을 알린다. 없으면 None."""
    left = [
        task
        for task in intent.extra_tasks
        if not (task == TaskName.FIND_NOTICES and wants_region_notices(intent))
    ]
    if not left:
        return None
    lines = [f"- {name}: '{example}'" for name, example in (TASK_GUIDES[task] for task in left)]
    return "\n".join(["함께 말씀하신 일은 아직 하지 않았어요. 이렇게 따로 말씀해 주세요.", *lines])
