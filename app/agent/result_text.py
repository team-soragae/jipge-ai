"""Tool 결과에 맞는 답변 문구. (Part: 에이전트 / 담당: 소민)

LLM을 쓰지 않고 코드가 고른다. 결과가 없거나 실패했으면 그대로 말한다(치명 오류 C5).
부족한 조건을 물은 뒤에는 그 조건만 답해도 이어서 추천한다(pending.py). "강남역"처럼 이름 없이
답하면 LLM이 무슨 조건인지 못 뽑을 수 있어, 조건 이름을 붙인 예시를 함께 보여 준다.
"""

from typing import Any

from app.agent.cards import FIELD_LABELS, describe_relax
from app.agent.condition_text import SIGUNGU_NAMES
from app.agent.intent import TaskName
from app.agent.pending import says_yes
from app.agent.policy_questions import (
    ASK_BIRTH_YEAR_TEXT,
    BIRTH_DATE,
    QUESTIONS,
    ask_questions,
    describe_undecided,
    says_only_age,
)
from app.core.exceptions import JipgeError

# 지역추천 조건을 물을 때 쓰는 이름
HOUSING_NAMES = {
    "conditions.work.address": "직장 위치(지하철역이나 동 이름)",
    "conditions.commute.maxMinutes": "최대 통근 시간",
    "conditions.budget.depositMaxKrw": "보증금 상한",
    "conditions.budget.monthlyRentMaxKrw": "월세 상한",
    "conditions.housing.rentTypes": "거래 유형(전세·월세)",
}
# 부족한 조건을 물을 때 보여 주는 답변 예시
ANSWER_EXAMPLES = {
    "conditions.work.address": "직장은 강남역",
    "conditions.commute.maxMinutes": "통근 30분",
    "conditions.budget.depositMaxKrw": "보증금 1000만원",
    "conditions.budget.monthlyRentMaxKrw": "월세 50만원",
    # 월세 상한을 말하면 거래 유형도 월세로 본다. 금액까지 보여 줘야 한 번 더 묻지 않는다
    "conditions.housing.rentTypes": "월세 50만원",
}
# 받을 수 있는 범위를 함께 알려 주는 조건 (housing_recommend_regions 명세 4절)
RANGE_TEXTS = {"conditions.commute.maxMinutes": "최대 통근 시간은 10분에서 120분 사이여야 해요."}
# 조건 값이 범위를 벗어난 오류. 뒤의 것은 가정한 값이 잘못됐을 때 정책 Tool이 준다
INVALID_VALUE_CODES = ("INVALID_CONDITION", "POLICY_INVALID_OVERRIDE_VALUE")
SAY_REQUEST_TEXT = (
    "무엇을 도와드릴지 말씀해 주세요. 예: '지원정책 자격 확인해줘', '지역 추천해줘', '공고 찾아줘'"
)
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
}


def describe_result(
    tool_name: str,
    result: dict[str, Any],
    tool_input: dict[str, Any] | None = None,
    birth_year: int | None = None,
) -> str:
    """Tool을 부른 결과에 맞는 문장을 고른다. tool_input은 공고 찾기, birth_year는 정책에서 쓴다."""
    status = result["status"]
    if tool_name == "policy_search_notices":
        answer = _describe_notices(result["data"]["notices"], (tool_input or {})["district_codes"])
    elif (tool_name, status) == ("policy_judge_eligibility", "NEED_MORE_INFO"):
        answer = describe_undecided(result, birth_year)
    elif (tool_name, status) == ("housing_recommend_regions", "NO_RESULT"):
        # 카드는 답변의 제안을 참고하라고만 적는다. 제안은 답변에 있어야 보인다
        suggestions = describe_relax(result["data"]["relax_suggestions"])
        if suggestions:
            answer = f"조건에 맞는 동네가 없어요. {suggestions}"
        else:
            answer = "조건에 맞는 동네가 없어요. 예산이나 통근 조건을 바꿔 다시 말씀해 주세요."
    else:
        answer = RESULT_TEXTS[tool_name, status]
    return answer


def has_asked_notices(notices: list[dict[str, Any]], asked_codes: list[str]) -> bool:
    """물어본 지역의 공고가 있는지 본다. 구를 말했으면 그 구의 공고가 있어야 한다.

    Tool은 구를 말해도 서울 전체 공고를 함께 준다. 그것만 보여 주면 그 구의 공고처럼 보인다.
    """
    if not asked_codes:
        return bool(notices)
    return any(notice["sigungu_code"] in asked_codes for notice in notices)


def offer_after_notices(result: dict[str, Any], asked_codes: list[str]) -> TaskName | None:
    """공고가 없을 때 답변에서 제안한 작업. _describe_notices의 질문과 짝이 맞아야 한다."""
    if has_asked_notices(result["data"]["notices"], asked_codes):
        return None
    return TaskName.FIND_NOTICES if asked_codes else TaskName.JUDGE_ELIGIBILITY


def _describe_notices(notices: list[dict[str, Any]], asked_codes: list[str]) -> str:
    """공고 목록에 맞는 문장. 이전 공고를 지금 모집 중인 것처럼 말하지 않는다(D-31).

    Tool이 서울 전체 공고를 함께 줄 수 있어, 말한 구의 공고가 있는지 여기서 확인한다.
    그 구의 공고가 하나도 없으면 카드도 없으므로 카드를 보라고 하지 않는다.
    """
    found_any = has_asked_notices(notices, asked_codes)
    if not found_any and asked_codes:
        names = "·".join(SIGUNGU_NAMES[code] for code in asked_codes)
        return (
            f"지금 {names}만 따로 모집하는 공고는 없어요. "
            "서울 전체에서 신청할 수 있는 공고를 찾아드릴까요?"
        )
    if not found_any:
        return (
            "지금 서울에서 모집 중인 공고를 찾지 못했어요. "
            "대신 받을 수 있는 지원정책을 확인해 드릴까요?"
        )
    current = [notice for notice in notices if not notice["is_previous"]]
    if not current:
        return (
            "지금 모집 중이거나 곧 시작하는 공고가 없어요. "
            "카드에서 최근 공고와 다음 모집 예상 시기를 확인해 보세요."
        )
    if not asked_codes:
        return (
            "서울 전체에서 공고를 찾았어요. 카드에서 접수 기간을 확인해 보세요.\n"
            "'강서구 공고 찾아줘'처럼 구를 말하면 그 구의 공고도 찾아볼게요."
        )
    found = {notice["sigungu_code"] for notice in current}
    empty = [SIGUNGU_NAMES[code] for code in asked_codes if code not in found]
    if empty:
        return (
            f"지금 {'·'.join(empty)}만 따로 모집하는 공고는 없어요. "
            "카드에서 다른 공고의 지역과 접수 기간을 확인해 보세요."
        )
    return "공고를 찾았어요. 카드에서 지역과 접수 기간을 확인해 보세요."


def ask_missing(missing_fields: list[dict[str, Any]], *, in_chat: bool = True) -> str:
    """조건이 부족해 추천하지 못했다고 알리고, 필요한 조건을 묻는다. 탭에는 말하라고 하지 않는다."""
    names = ", ".join(HOUSING_NAMES[field["path"]] for field in missing_fields)
    text = f"지역을 추천하려면 조건이 더 필요해요: {names}"
    if not in_chat:
        return text
    example = ", ".join(ANSWER_EXAMPLES[field["path"]] for field in missing_fields)
    return f"{text}\n이 조건만 답해 주셔도 돼요. 예: '{example}'"


def ask_again(pending: dict[str, Any] | None, text: str, state: dict[str, Any]) -> str | None:
    """물은 조건의 답을 읽지 못했을 때의 글. 나이나 "응"처럼 다시 물어야 하는 말이 아니면 None.

    LLM에 맡기면 "계속 진행해 드릴까요?"라고 되물어 "응"과 같은 질문만 되풀이했다.
    """
    paths = pending["paths"] if pending else []
    if BIRTH_DATE in paths and says_only_age(text):
        return ASK_BIRTH_YEAR_TEXT
    if not says_yes(text):
        return None
    asked = [path for path in QUESTIONS if path in paths]
    if asked:
        person = (state.get("conditions") or {}).get("person") or {}
        return ask_questions(asked, person.get("birthYear"))
    if "conditions.housing.rentTypes" in paths:
        # 거래 유형을 물을 때 함께 넣어 둔 월세 상한은 물은 조건이 아니다(pending.py)
        paths = [path for path in paths if path != "conditions.budget.monthlyRentMaxKrw"]
    fields = [{"path": path} for path in paths if path in HOUSING_NAMES]
    return ask_missing(fields) if fields else SAY_REQUEST_TEXT


def rejected_paths(error: JipgeError) -> list[str]:
    """explain_error가 안내하는 오류에서, 받지 못한 조건의 state 경로."""
    if error.code in INVALID_VALUE_CODES:
        return error.detail["paths"]
    return ["conditions.work.address"]


def explain_error(error: JipgeError, *, in_chat: bool = True) -> str | None:
    """사용자가 조건을 고치면 되는 오류의 안내 문구. 그런 오류가 아니면 None."""
    if error.code in INVALID_VALUE_CODES:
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
