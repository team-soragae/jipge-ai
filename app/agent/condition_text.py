"""바뀐 조건을 답변에 적는 문구. (Part: 에이전트 / 담당: 소민)

LLM을 쓰지 않고 코드가 만든다. 저장한 값과 답변의 숫자가 항상 같아야 한다(NFR-014).
소득·자산은 이름만 적는다. 답변은 recentMessages에 남는데, 거기에는 원값을 넣지 않는다
(상태 설계서 2절 "소득·자산").
"""

from typing import Any

from app.agent.conditions import choose_changes, choose_unsure, only_new
from app.agent.intent import SEOUL_SIGUNGU_CODES, Intent, SlotPath

SIGUNGU_NAMES = {code: name for name, code in SEOUL_SIGUNGU_CODES.items()}
# 이름은 화면(jipge-frontend cardFormat.ts), 정책정의서 6절 "선호 조건"과 같다
VALUE_NAMES = SIGUNGU_NAMES | {
    "JEONSE": "전세",
    "MONTHLY": "월세",
    "COMMUTE": "통근",
    "COST": "비용",
    "SAFETY": "안전",
    "CONVENIENCE": "편의시설",
    "PARK": "공원",
}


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


def describe_condition(path: SlotPath, value: Any) -> str:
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


def _describe_all(changes: dict[SlotPath, Any]) -> str:
    return ", ".join(describe_condition(path, value) for path, value in changes.items())


def add_condition_text(answer: str, state: dict[str, Any], text: str, intent: Intent) -> str:
    """저장한 조건은 답변 앞에, 실제인지 모르는 조건은 답변 뒤에 적는다. 없으면 그대로다."""
    conditions = state.get("conditions") or {}
    saved = only_new(conditions, choose_changes(text, intent))
    unsure = only_new(conditions, choose_unsure(text, intent))
    if saved:
        return f"조건을 반영했어요: {_describe_all(saved)}\n\n{answer}"
    if unsure:
        return (
            f"{answer}\n\n가정으로 보고 저장하지 않은 조건이 있어요: {_describe_all(unsure)}\n"
            "지금 실제 조건인가요? 맞으면 '만약' 같은 말을 빼고 다시 질문해 주세요."
        )
    return answer
