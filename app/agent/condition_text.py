"""바뀐 조건을 답변에 적는 문구. (Part: 에이전트 / 담당: 소민)

LLM을 쓰지 않고 코드가 만든다. 저장한 값과 답변의 숫자가 항상 같아야 한다(NFR-014).
소득·자산은 이름만 적는다. 답변은 recentMessages에 남는데, 거기에는 원값을 넣지 않는다
(상태 설계서 2절 "소득·자산").
"""

from collections.abc import Mapping
from typing import Any

from app.agent.conditions import (
    choose_changes,
    choose_unsure,
    only_new,
    says_household_size,
)
from app.agent.intent import SEOUL_SIGUNGU_CODES, Intent, SlotPath

SIGUNGU_NAMES = {code: name for name, code in SEOUL_SIGUNGU_CODES.items()}
# 이름은 화면(jipge-frontend cardFormat.ts), 정책정의서 6절 "선호 조건"과 같다
VALUE_NAMES = SIGUNGU_NAMES | {
    "JEONSE": "전세",
    "MONTHLY": "월세",
    "MONTHLY_RENT": "월세",
    "COMMUTE": "통근",
    "COST": "비용",
    "SAFETY": "안전",
    "CONVENIENCE": "편의시설",
    "PARK": "공원",
    "APT": "아파트",
    "ROW_HOUSE": "연립·다세대",
    "OFFICETEL": "오피스텔",
    "DETACHED": "단독·다가구",
    "UNDER_20": "20㎡ 이하",
    "A20_40": "20~40㎡",
    "A40_60": "40~60㎡",
    "OVER_60": "60㎡ 초과",
}

GUESSED_SIZE_TEXT = (
    "가구원은 1명으로 봤어요. 따로 살더라도 배우자나 자녀가 있으면 "
    "'가구원은 2명이야'처럼 알려 주세요."
)
START_GUIDE = (
    "이어서 궁금한 것을 물어보세요.\n"
    "지역 추천은 직장 위치와 통근 시간이 필요해요. "
    "예: '강남역까지 40분 안으로 지역 추천해줘'\n"
    "지원정책은 '청년월세 지원 받을 수 있어?'처럼 물어보세요."
)


def _format_krw(value: int) -> str:
    """원 단위 금액을 읽기 쉽게 적는다. 예: 120000000 → 1억 2,000만 원"""
    eok, rest = divmod(value, 100_000_000)
    man, won = divmod(rest, 10_000)
    parts = [f"{n:,}{unit}" for n, unit in ((eok, "억"), (man, "만")) if n]
    if won or not parts:
        return " ".join([*parts, f"{won:,}원"])
    return f"{' '.join(parts)} 원"


def _format_names(value: str | list[str]) -> str:
    codes = value if isinstance(value, list) else [value]
    return "·".join(VALUE_NAMES[code] for code in codes)


def describe_value(path: str, value: Any) -> str:
    """가정한 값만 짧은 말로 바꾼다. 예: 65만 원. 소득·자산은 값을 적지 않는다."""
    match path:
        case SlotPath.LEASE_SIGUNGUCODE:
            return _format_names(value)
        case SlotPath.LEASE_DEPOSITKRW | SlotPath.LEASE_MONTHLYRENTKRW:
            return _format_krw(value)
        case SlotPath.LEASE_TENURETYPE:
            return _format_names(value)
        case SlotPath.PERSON_LIVESWITHPARENTS:
            return "함께 거주" if value else "따로 거주"
        case SlotPath.HOUSEHOLD_SIZE:
            return f"{value}명"
        case _:
            return "가정한 값"


def describe_condition(path: str, value: Any) -> str:
    """조건 하나를 짧은 말로 바꾼다. 예: 월세 50만 원 이하"""
    match path:
        case SlotPath.WORK_ADDRESS:
            return f"직장 {value}"
        case SlotPath.COMMUTE_MAXMINUTES:
            return f"통근 {value}분 이내"
        case SlotPath.BUDGET_DEPOSITMAXKRW:
            return f"보증금 {_format_krw(value)} 이하"
        case SlotPath.BUDGET_MONTHLYRENTMAXKRW:
            return f"월세 {_format_krw(value)} 이하"
        case SlotPath.HOUSING_RENTTYPES:
            return f"거래 유형 {_format_names(value)}"
        # 아래 세 조건은 시작 카드에서만 받는다. 채팅에서는 아직 뽑지 않아 SlotPath에 없다
        case "budget.maintenanceFeeMaxKrw":
            return f"관리비 {_format_krw(value)} 이하"
        case "housing.buildingTypes":
            return f"주택 유형 {_format_names(value)}"
        case "housing.areaBands":
            return f"면적 {_format_names(value)}"
        case SlotPath.PREFERENCES:
            return f"선호 조건 {_format_names(value)}"
        case SlotPath.REGION_SIGUNGUCODES:
            return f"희망 지역 {_format_names(value)}"
        case SlotPath.LEASE_SIGUNGUCODE:
            return f"지금 사는 곳 {_format_names(value)}"
        case SlotPath.LEASE_DEPOSITKRW:
            return f"지금 집 보증금 {_format_krw(value)}"
        case SlotPath.LEASE_MONTHLYRENTKRW:
            return f"지금 집 월세 {_format_krw(value)}"
        case SlotPath.INCOME_HOUSEHOLDMONTHLYKRW:
            return "월 소득"  # 금액은 적지 않는다
        case SlotPath.ASSET_OWNSHOME:
            return "주택 보유 여부"  # 값은 적지 않는다
        case SlotPath.LEASE_TENURETYPE:
            return f"지금 집 {_format_names(value)}"
        case SlotPath.PERSON_BIRTHYEAR:
            return f"{value}년생"
        case SlotPath.PERSON_BIRTHDATE:
            return "생년월일"  # 날짜는 적지 않는다
        case SlotPath.PERSON_LIVESWITHPARENTS:
            return f"부모님과 {'함께' if value else '따로'} 거주"
        case SlotPath.HOUSEHOLD_SIZE:
            return f"가구원 {value}명"
        case _:
            raise ValueError(f"이름이 없는 조건: {path}")


def _describe_all(changes: Mapping[str, Any]) -> str:
    return ", ".join(describe_condition(path, value) for path, value in changes.items())


def describe_start(submitted: dict[str, Any]) -> str:
    """새 대화 시작 카드를 제출했을 때의 답변. 저장한 조건과 다음에 할 말을 알려 준다.

    카드에는 직장 위치와 통근 시간이 없어 바로 추천할 수 없다. 추천했다고 말하지 않는다.
    """
    filled = {path: value for path, value in submitted.items() if value is not None}
    saved = f"조건을 저장했어요: {_describe_all(filled)}" if filled else "조건 없이 시작할게요."
    return f"{saved}\n\n{START_GUIDE}"


def add_condition_text(answer: str, state: dict[str, Any], text: str, intent: Intent) -> str:
    """저장한 조건은 답변 앞에, 실제인지 모르는 조건은 답변 뒤에 적는다. 없으면 그대로다."""
    conditions = state.get("conditions") or {}
    saved = only_new(conditions, choose_changes(text, intent))
    unsure = only_new(conditions, choose_unsure(text, intent))
    if saved:
        told = f"조건을 반영했어요: {_describe_all(saved)}"
        if saved.get(SlotPath.HOUSEHOLD_SIZE) == 1 and not says_household_size(text):
            told = f"{told}\n{GUESSED_SIZE_TEXT}"
        return f"{told}\n\n{answer}"
    if unsure:
        return (
            f"{answer}\n\n가정으로 보고 저장하지 않은 조건이 있어요: {_describe_all(unsure)}\n"
            "지금 실제 조건인가요? 맞으면 '만약' 같은 말을 빼고 다시 질문해 주세요."
        )
    return answer
