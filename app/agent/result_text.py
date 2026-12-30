"""Tool 결과에 맞는 답변 문구. (Part: 에이전트 / 담당: 소민)

LLM을 쓰지 않고 코드가 고른다. 결과가 없거나 실패했으면 그대로 말한다(치명 오류 C5).
추천 카드가 나오기 전에는 조건만 짧게 답하면 이어서 추천하지 못한다(follow_up.py).
그래서 부족한 조건을 물을 때는 추천 요청과 함께 다시 말하도록 안내한다.
"""

from typing import Any

from app.agent.cards import FIELD_LABELS, describe_relax
from app.core.exceptions import JipgeError

# 지역추천 조건을 물을 때 쓰는 이름
HOUSING_NAMES = {
    "conditions.work.address": "직장 위치(지하철역이나 동 이름)",
    "conditions.commute.maxMinutes": "최대 통근 시간",
    "conditions.budget.depositMaxKrw": "보증금 상한",
    "conditions.budget.monthlyRentMaxKrw": "월세 상한",
    "conditions.housing.rentTypes": "거래 유형(전세·월세)",
}
# 받을 수 있는 범위를 함께 알려 주는 조건 (housing_recommend_regions 명세 4절)
RANGE_TEXTS = {"conditions.commute.maxMinutes": "최대 통근 시간은 10분에서 120분 사이여야 해요."}
RETRY_REGION = "넣어서 '지역 추천해줘'라고 다시 말씀해 주세요."

# (Tool 이름, 결과 상태)별 문장. 수치는 적지 않는다. 완화 제안만 Tool 결과 그대로 적는다(NFR-014)
RESULT_TEXTS = {
    (
        "housing_recommend_regions",
        "OK",
    ): "조건에 맞는 지역을 찾았어요. 카드에서 시세와 통근 시간을 확인해 보세요.",
    (
        "policy_judge_eligibility",
        "OK",
    ): "지원정책 자격을 확인했어요. 카드에서 조건별 결과를 확인해 보세요.",
    (
        "policy_judge_eligibility",
        "NEED_MORE_INFO",
    ): "자격을 모두 판정하려면 조건이 더 필요해요. 카드에서 지금까지의 결과를 확인해 보세요.",
}


def describe_result(tool_name: str, result: dict[str, Any]) -> str:
    """Tool을 부른 결과에 맞는 문장을 고른다."""
    status = result["status"]
    if (tool_name, status) == ("housing_recommend_regions", "NO_RESULT"):
        # 카드는 "아래 답변의 제안을 참고해 주세요"라고만 적는다. 제안은 답변에 있어야 보인다
        suggestions = describe_relax(result["data"]["relax_suggestions"])
        if suggestions:
            answer = f"조건에 맞는 동네가 없어요. {suggestions}"
        else:
            answer = "조건에 맞는 동네가 없어요. 예산이나 통근 조건을 바꿔 다시 말씀해 주세요."
    else:
        answer = RESULT_TEXTS[tool_name, status]
    if any(a["reason_code"] == "ADAPTER_DERIVED_MONTHLY_RENT" for a in result["assumptions"]):
        found = "찾았어요" if status == "OK" else "찾아봤어요"
        answer += f"\n거래 유형을 말씀하지 않으셔서 월세로 {found}."
    return answer


def ask_missing(missing_fields: list[dict[str, Any]], *, in_chat: bool = True) -> str:
    """조건이 부족해 추천하지 못했다고 알리고, 필요한 조건을 묻는다. 탭에는 말하라고 하지 않는다."""
    names = ", ".join(HOUSING_NAMES[field["path"]] for field in missing_fields)
    text = f"지역을 추천하려면 조건이 더 필요해요: {names}"
    return f"{text}\n이 조건을 {RETRY_REGION}" if in_chat else text


def rejected_paths(error: JipgeError) -> list[str]:
    """explain_error가 안내하는 오류에서, 받지 못한 조건의 state 경로."""
    if error.code == "INVALID_CONDITION":
        return error.detail["paths"]
    return ["conditions.work.address"]


def explain_error(error: JipgeError, *, in_chat: bool = True) -> str | None:
    """사용자가 조건을 고치면 되는 오류의 안내 문구. 그런 오류가 아니면 None."""
    if error.code == "INVALID_CONDITION":
        text = "\n".join(_explain_invalid(path) for path in error.detail["paths"])
        return f"{text}\n확인하고 다시 말씀해 주세요." if in_chat else text
    if error.code == "HOUSING_ADDRESS_AMBIGUOUS":
        candidates = ", ".join(error.detail["candidates"])
        text = f"{error.message}\n후보: {candidates}"
        return f"{text}\n구 이름까지 {RETRY_REGION}" if in_chat else text
    if error.code in ("HOUSING_ADDRESS_NOT_FOUND", "HOUSING_ADDRESS_OUT_OF_RANGE"):
        return f"{error.message}\n직장 위치를 {RETRY_REGION}" if in_chat else error.message
    return None


def _explain_invalid(path: str) -> str:
    if path in RANGE_TEXTS:
        return RANGE_TEXTS[path]
    name = HOUSING_NAMES.get(path) or FIELD_LABELS.get(path) or "입력한 조건"
    return f"{name} 값을 사용할 수 없어요."
