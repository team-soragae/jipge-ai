"""의도 분류와 조건 추출. (Part: 에이전트 / 담당: 소민)

사용자 문장에서 Agent Task와 조건을 뽑는다. LLM이 없거나 실패하면 키워드로 Task만 고른다.
LLM은 말한 그대로의 값과 단위를 뽑고, 원·분·구 코드로 바꾸는 것은 코드가 한다.
LLM 함수는 밖에서 받는다. 제공사가 바뀌어도 이 파일은 그대로다(ai#23).
"""

import logging
import math
import re
from collections.abc import Awaitable, Callable
from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agent.llm_limit import LLMCallBlockedError
from app.core.config import get_settings
from app.core.llm_log import classify_error, record_fallback

logger = logging.getLogger(__name__)


# 값은 UPPER_SNAKE_CASE (공통 계약 2.1절, docs/agent/task-catalog.md)
# 독스트링은 JSON 스키마에 들어가 LLM도 읽는다. 개발자용 설명은 주석에 쓴다
class TaskName(StrEnum):
    """사용자가 원하는 작업의 종류."""

    RECOMMEND_REGIONS = "RECOMMEND_REGIONS"
    JUDGE_ELIGIBILITY = "JUDGE_ELIGIBILITY"
    SIMULATE_ELIGIBILITY = "SIMULATE_ELIGIBILITY"
    FIND_NOTICES = "FIND_NOTICES"
    SEARCH_NOTICE_TEXT = "SEARCH_NOTICE_TEXT"
    START_RISK_ANALYSIS = "START_RISK_ANALYSIS"
    ASK_RISK_REPORT = "ASK_RISK_REPORT"


class Scope(StrEnum):
    """conditions는 지금 사실이거나 실제로 원하는 조건, whatIf는 아직 일어나지 않은 가정."""

    CONDITIONS = "conditions"
    WHAT_IF = "whatIf"


# 값은 state 경로다. state에서는 앞에 `conditions.`가 붙는다(상태 설계서 3.1절)
class SlotPath(StrEnum):
    WORK_ADDRESS = "work.address"
    COMMUTE_MAXMINUTES = "commute.maxMinutes"
    BUDGET_DEPOSITMAXKRW = "budget.depositMaxKrw"
    BUDGET_MONTHLYRENTMAXKRW = "budget.monthlyRentMaxKrw"
    HOUSING_RENTTYPES = "housing.rentTypes"
    PREFERENCES = "preferences"
    REGION_SIGUNGUCODES = "region.sigunguCodes"
    INCOME_HOUSEHOLDMONTHLYKRW = "income.householdMonthlyKrw"
    ASSET_OWNSHOME = "asset.ownsHome"
    LEASE_SIGUNGUCODE = "lease.sigunguCode"
    LEASE_DEPOSITKRW = "lease.depositKrw"
    LEASE_MONTHLYRENTKRW = "lease.monthlyRentKrw"
    LEASE_TENURETYPE = "lease.tenureType"
    # 연도만 말했으면 연도만 저장한다. 말하지 않은 생일을 지어내지 않는다
    # Tool에 넘길 날짜는 tool_inputs.py가 채운다
    PERSON_BIRTHYEAR = "person.birthYear"
    PERSON_BIRTHDATE = "person.birthDate"
    PERSON_LIVESWITHPARENTS = "person.livesWithParents"
    HOUSEHOLD_SIZE = "household.size"


class Unit(StrEnum):
    """숫자의 단위. 숫자가 아니면 NONE."""

    NONE = "NONE"
    WON = "WON"
    MANWON = "MANWON"
    MINUTES = "MINUTES"
    HOURS = "HOURS"


class Period(StrEnum):
    """소득의 기간. 소득이 아니면 NONE."""

    NONE = "NONE"
    MONTH = "MONTH"
    YEAR = "YEAR"


class SlotItem(BaseModel):
    """사용자가 말한 조건 하나."""

    model_config = ConfigDict(extra="forbid")

    scope: Scope
    path: SlotPath
    value: str = Field(
        description="말한 값. 금액과 시간은 숫자만 쓴다. 예: 보증금 1억 2천은 12000(단위 MANWON). "
        "지역은 구 이름, 거래 유형은 JEONSE나 MONTHLY, "
        "집 보유와 부모와 함께 사는지는 true나 false, "
        "지금 집의 전월세는 JEONSE나 MONTHLY_RENT, 출생연도는 1999, 생년월일은 1999-03-05, "
        "중요하게 보는 것은 COMMUTE, COST, SAFETY, CONVENIENCE, PARK 중 하나"
    )
    unit: Unit
    period: Period


class Intent(BaseModel):
    """사용자 문장의 의도와 조건."""

    model_config = ConfigDict(extra="forbid")

    # 기본값을 주지 않는다. LLM이 키를 빼먹은 실패를 "해당 없음"으로 오해하지 않기 위해서다
    task: TaskName | None = Field(
        description="사용자가 원하는 작업. 목록의 어느 작업에도 해당하지 않으면 null"
    )
    slots: list[SlotItem] = Field(
        description="사용자가 말한 조건. 말하지 않은 조건은 넣지 않는다. "
        "값이 여러 개면 하나씩 나눈다"
    )
    # 맨 뒤에 둔다. slots 앞에 두면 말한 구를 빠뜨리는 일이 있었다(ai#30 비교)
    # 빠뜨리면 "없음"으로 본다. 하나만 실행하고 끝나므로 키워드 분류로 넘기는 것보다 낫다
    extra_tasks: list[TaskName] = Field(
        default_factory=list,
        description="같은 문장에서 task와 함께 요청한 나머지 작업. 하나만 요청했으면 빈 목록",
    )


# 문장을 받아 await하면 Intent가 나오는 함수
IntentLLM = Callable[[str], Awaitable[Intent]]


# ---------------------------------------------------------------------------
# 조건 변환: LLM이 뽑은 글자 → state에 넣을 값
# ---------------------------------------------------------------------------
SEOUL_SIGUNGU_CODES = {
    "종로구": "11110",
    "중구": "11140",
    "용산구": "11170",
    "성동구": "11200",
    "광진구": "11215",
    "동대문구": "11230",
    "중랑구": "11260",
    "성북구": "11290",
    "강북구": "11305",
    "도봉구": "11320",
    "노원구": "11350",
    "은평구": "11380",
    "서대문구": "11410",
    "마포구": "11440",
    "양천구": "11470",
    "강서구": "11500",
    "구로구": "11530",
    "금천구": "11545",
    "영등포구": "11560",
    "동작구": "11590",
    "관악구": "11620",
    "서초구": "11650",
    "강남구": "11680",
    "송파구": "11710",
    "강동구": "11740",
}
# 허용 값은 상태 설계서 3.2절, housing_recommend_regions 명세와 같다
ALLOWED_VALUES = {
    SlotPath.HOUSING_RENTTYPES: {"JEONSE", "MONTHLY"},
    SlotPath.PREFERENCES: {"COMMUTE", "COST", "SAFETY", "CONVENIENCE", "PARK"},
}
BOOL_PATHS = {SlotPath.ASSET_OWNSHOME, SlotPath.PERSON_LIVESWITHPARENTS}
TENURE_TYPES = {"JEONSE": "JEONSE", "MONTHLY": "MONTHLY_RENT", "MONTHLY_RENT": "MONTHLY_RENT"}
SIGUNGU_PATHS = {SlotPath.REGION_SIGUNGUCODES, SlotPath.LEASE_SIGUNGUCODE}
LIST_PATHS = {SlotPath.HOUSING_RENTTYPES, SlotPath.REGION_SIGUNGUCODES, SlotPath.PREFERENCES}
NUMBER_PATHS = {
    SlotPath.COMMUTE_MAXMINUTES,
    SlotPath.BUDGET_DEPOSITMAXKRW,
    SlotPath.BUDGET_MONTHLYRENTMAXKRW,
    SlotPath.INCOME_HOUSEHOLDMONTHLYKRW,
    SlotPath.LEASE_DEPOSITKRW,
    SlotPath.LEASE_MONTHLYRENTKRW,
}


def _to_number(text: str, unit: Unit, period: Period) -> int | None:
    """금액은 원, 시간은 분, 소득은 월 단위 정수로 바꾼다."""
    try:
        number = float(text.replace(",", ""))
    except ValueError:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    if unit == Unit.MANWON:
        number *= 10_000
    if unit == Unit.HOURS:
        number *= 60
    if period == Period.YEAR:
        number /= 12
    return round(number)


def _to_birth_year(text: str) -> int | None:
    """출생연도. "99년생"처럼 두 자리면 30보다 작을 때만 2000년대로 본다."""
    found = re.fullmatch(r"(\d{4}|\d{2})(?:년생?)?", text)
    if found is None:
        return None
    year = int(found[1])
    if year < 100:
        year += 2000 if year < 30 else 1900
    return year if 1900 <= year <= 2100 else None


def _to_birth_date(text: str) -> str | None:
    """생년월일. state에는 1999-03-05 모양의 글자로 넣는다."""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _to_count(text: str) -> int | None:
    found = re.fullmatch(r"(\d{1,2})명?", text)
    return int(found[1]) if found and int(found[1]) > 0 else None


def convert_slot(slot: SlotItem) -> Any | None:
    """말한 값을 state에 넣을 값으로 바꾼다. 바꿀 수 없으면 None."""
    text = slot.value.strip()
    if slot.path in NUMBER_PATHS:
        return _to_number(text, slot.unit, slot.period)
    if slot.path in SIGUNGU_PATHS:
        return SEOUL_SIGUNGU_CODES.get(text if text.endswith("구") else f"{text}구")
    if slot.path == SlotPath.PERSON_BIRTHYEAR:
        return _to_birth_year(text)
    if slot.path == SlotPath.PERSON_BIRTHDATE:
        return _to_birth_date(text)
    if slot.path == SlotPath.HOUSEHOLD_SIZE:
        return _to_count(text)
    if slot.path == SlotPath.LEASE_TENURETYPE:
        return TENURE_TYPES.get(text)
    if slot.path in BOOL_PATHS:
        return {"true": True, "false": False}.get(text.lower())
    if slot.path in ALLOWED_VALUES:
        return text if text in ALLOWED_VALUES[slot.path] else None
    return text or None


def collect_slots(slots: list[SlotItem], scope: Scope) -> dict[SlotPath, Any]:
    """한 범위의 조건을 {경로: 값}으로 모은다. 확실하지 않은 조건은 뺀다.

    - 바꿀 수 없는 값은 뺀다. 예: 구 이름이 아닌 "서울"
    - 값이 하나여야 하는 조건에 서로 다른 값이 오면 어느 쪽인지 알 수 없어 뺀다
    """
    found: dict[SlotPath, list[Any]] = {}
    for slot in slots:
        if slot.scope != scope:
            continue
        value = convert_slot(slot)
        if value is None:
            # 값은 남기지 않는다. 소득이나 위치가 들어갈 수 있다(common.md 6절)
            logger.info("바꿀 수 없는 조건을 뺀다: %s", slot.path)
            continue
        values = found.setdefault(slot.path, [])
        if value not in values:
            values.append(value)

    collected: dict[SlotPath, Any] = {}
    for path, values in found.items():
        if path in LIST_PATHS:
            collected[path] = values
        elif len(values) == 1:
            collected[path] = values[0]
        else:
            logger.info("값이 서로 다른 조건을 뺀다: %s", path)
    if SlotPath.PERSON_BIRTHDATE in collected:
        collected.pop(SlotPath.PERSON_BIRTHYEAR, None)  # 생년월일에 연도가 들어 있다
    return collected


# ---------------------------------------------------------------------------
# 의도 분류
# ---------------------------------------------------------------------------
# 앞에서부터 검사해 처음 걸린 Task를 고른다. "월세"처럼 두 Task에 다 나오는 말이 있어
# 더 구체적인 정책 키워드를 먼저 둔다. 키워드는 띄어쓰기 없이 적는다.
TASK_KEYWORDS: list[tuple[TaskName, tuple[str, ...]]] = [
    (
        TaskName.JUDGE_ELIGIBILITY,
        ("월세지원", "청년월세", "지원금", "자격", "받을수", "혜택", "정책", "신청"),
    ),
    (
        TaskName.RECOMMEND_REGIONS,
        ("동네", "지역", "추천", "어디", "살기", "출퇴근", "통근"),
    ),
]


def classify_task(text: str) -> TaskName | None:
    """문장의 키워드로 Task를 고른다. 맞는 Task가 없으면 None."""
    normalized = text.replace(" ", "")
    for task, keywords in TASK_KEYWORDS:
        if any(keyword in normalized for keyword in keywords):
            return task
    return None


async def extract_intent(text: str, llm: IntentLLM | None) -> Intent:
    """LLM으로 의도와 조건을 뽑는다. LLM이 없거나 실패하면 키워드로 의도만 고른다.

    하루 호출 상한에 걸리면 LLMCallBlockedError를 그대로 올린다. 턴이 실패로 끝난다.
    """
    if llm is None:
        record_fallback("NO_KEY" if get_settings().llm_on else "LLM_OFF")
        return Intent(task=classify_task(text), slots=[])
    try:
        return await llm(text)
    except LLMCallBlockedError:
        raise  # 비용 때문에 막은 것이라 키워드로 바꿔 이어 가지 않는다
    # 네트워크 오류·시간 초과·응답 검증 실패를 모두 키워드로 대신하므로 넓게 잡는다
    except Exception as exc:
        # 예외 종류만 남긴다. 메시지에는 사용자 문장이 들어갈 수 있다(common.md 6절)
        logger.warning("의도 분석 LLM 실패, 키워드로 분류: %s", type(exc).__name__)
        record_fallback(classify_error(exc))
        return Intent(task=classify_task(text), slots=[])
