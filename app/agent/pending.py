"""되물은 뒤, 답을 받으면 작업을 이어 간다. (Part: 에이전트 / 담당: 소민)

의도 분석은 이번 문장만 본다. 그래서 "30분"이라고만 답하면 작업을 못 정한다.
물어볼 때 작업과 조건 경로를 state.pendingQuestion에 남기고, 다음 턴에서 꺼내 쓴다.
"찾아드릴까요?"처럼 제안한 것은 조건 경로를 비워 둔다. 바로 다음 답이 "응"이면 그 작업을 한다.
"""

import re
from typing import Any

from app.agent.intent import Intent, Scope, SlotPath, TaskName, collect_slots

# 문장 전체가 승낙이나 거절일 때만 맞다. "응 근데 월세는?"은 아니다. 띄어쓰기와 문장부호는 빼고 본다
YES = re.compile(
    r"(?:응+|웅|어|네+|넵|넹|예|ㅇㅇ?|그래요?|좋아요?|부탁해요?|부탁드려요)?"
    r"(?:(?:찾아|알려|보여|확인해|해)(?:줘요?|주세요|봐줘요?|봐주세요)|부탁해요?|부탁드려요|좋아요?)?"
)
NO = re.compile(
    r"아니야?|아니요|아뇨|아니오|ㄴㄴ?|싫어요?|괜찮아요?|됐어요?|필요없어요?|안해도돼요?"
)
NOT_LETTER = re.compile(r"[^가-힣ㄱ-ㅎ]")
# 지금 집을 물었을 때 "1000에 50", "관악구"처럼 값만 답한 문장. 의도 분석은 찾는 집으로 읽는다.
# 다른 말이 섞이면 맞지 않는다. "월세 50 이하로 찾아줘"는 실제로 집을 찾는 말이다
HOME_ANSWER = re.compile(
    r"(?:[가-힣]{1,3}구|지금|현재|보증금|월세|전세|집|\d+|[억천백십만원]"
    r"|살고있어요?|살아요?|내고있어요?|정도|입니다|이에요|예요|이고|이야|이요|에|은|는|로|이|야|요)++"
)
NOT_HOME_ANSWER = re.compile(r"[^가-힣0-9a-zA-Z]")
SEARCH_TO_HOME = {
    SlotPath.BUDGET_DEPOSITMAXKRW: SlotPath.LEASE_DEPOSITKRW,
    SlotPath.BUDGET_MONTHLYRENTMAXKRW: SlotPath.LEASE_MONTHLYRENTKRW,
    SlotPath.REGION_SIGUNGUCODES: SlotPath.LEASE_SIGUNGUCODE,
    SlotPath.HOUSING_RENTTYPES: SlotPath.LEASE_TENURETYPE,
}
DECLINED_TEXT = "알겠어요. 필요하면 언제든 말씀해 주세요."


def make_offer(task: TaskName) -> dict[str, Any]:
    """ "찾아드릴까요?"라고 제안한 작업을 state.pendingQuestion에 넣을 값으로 만든다."""
    return {"task": task.value, "paths": []}


def is_offer(pending: dict[str, Any] | None) -> bool:
    return pending is not None and not pending["paths"]


def says_yes(text: str) -> bool:
    answer = NOT_LETTER.sub("", text)
    return bool(answer) and YES.fullmatch(answer) is not None


def says_no(text: str) -> bool:
    return NO.fullmatch(NOT_LETTER.sub("", text)) is not None


def make_pending(task: TaskName, missing_paths: list[str]) -> dict[str, Any]:
    """state.pendingQuestion에 넣을 값을 만든다. missing_paths는 `conditions.`로 시작한다."""
    # {"task": ..., "paths": ...}를 돌려준다
    # 거래 유형을 물으면 "월세 50만원"처럼 월세 상한으로 답하기도 한다
    if "conditions.housing.rentTypes" in missing_paths:
        missing_paths = [*missing_paths, "conditions.budget.monthlyRentMaxKrw"]
    # 생년월일을 물으면 "1999년생"처럼 연도만 답하기도 한다
    if "conditions.person.birthDate" in missing_paths:
        missing_paths = [*missing_paths, "conditions.person.birthYear"]
    return {"task": task.value, "paths": missing_paths}


def read_as_current_home(intent: Intent, pending: dict[str, Any] | None, text: str) -> Intent:
    """자격 확인에서 지금 집을 물었고 값만 답했으면, 찾는 집이 아니라 지금 집의 조건으로 읽는다."""
    if pending is None or pending["task"] != TaskName.JUDGE_ELIGIBILITY:
        return intent
    if intent.task not in (None, TaskName.RECOMMEND_REGIONS):
        return intent
    asked_home = any(f"conditions.{path}" in pending["paths"] for path in SEARCH_TO_HOME.values())
    if not asked_home or not HOME_ANSWER.fullmatch(NOT_HOME_ANSWER.sub("", text)):
        return intent
    home_paths = set(SEARCH_TO_HOME.values())
    slots = [
        slot.model_copy(update={"path": SEARCH_TO_HOME.get(slot.path, slot.path)})
        for slot in intent.slots
        if slot.path in SEARCH_TO_HOME or slot.path in home_paths
    ]
    if not slots:
        return intent
    return intent.model_copy(
        update={"task": TaskName.JUDGE_ELIGIBILITY, "slots": slots, "extra_tasks": []}
    )


def resume_task(intent: Intent, pending: dict[str, Any] | None, text: str) -> Intent:
    """작업을 못 정했지만 물어본 조건에 답했거나 제안을 승낙했으면, 그 작업으로 바꾼다."""
    # 이어 갈 필요가 없는 두 경우는 intent를 그대로 돌려준다
    if pending is None or intent.task is not None:
        return intent
    if is_offer(pending):
        if says_yes(text):
            return intent.model_copy(update={"task": TaskName(pending["task"])})
        return intent
    # 이번 문장의 실제 조건을 모은다 (가정은 빼고)
    answered = collect_slots(intent.slots, Scope.CONDITIONS)
    # 그중 물어본 경로가 하나라도 있는지 본다 (경로 모양 맞추기)
    has_answer = any(f"conditions.{path}" in pending["paths"] for path in answered)
    # 있으면 작업만 바꾼 새 Intent, 없으면 그대로
    if has_answer:
        return intent.model_copy(update={"task": TaskName(pending["task"])})
    return intent
