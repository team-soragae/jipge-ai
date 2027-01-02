"""대화 조건을 Tool 입력으로 바꾸기. (Part: 에이전트 / 담당: 소민)

state는 camelCase, Tool 입력은 snake_case다(공통 계약 5.3절). 여기서는 dict만 만들고,
타입과 범위는 Tool의 입력 모델이 검사한다(app/agent에서 domains를 직접 import하지 않는다).
모르는 값은 None으로 둔다. 0, False, []로 바꾸지 않는다(공통 계약 3절).
"""

from datetime import date
from typing import Any

from pydantic.alias_generators import to_snake

# 정책 판정이 쓰는 조건 묶음 (docs/tools/policy_judge_eligibility.md 4절)
EXEMPT_AGE = 30  # 국토부는 만 30세부터 부모 소득·재산을 보지 않는다(policy-rules exempt_age)
POLICY_GROUPS = ("person", "household", "income", "originHousehold", "asset", "lease", "benefit")


def _snake_keys(group: dict[str, Any]) -> dict[str, Any]:
    return {to_snake(key): value for key, value in group.items()}


def build_policy_input(
    conditions: dict[str, Any], evaluation_date: date
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """policy_judge_eligibility 입력과, 코드가 채운 값의 기록(assumptions)을 만든다.

    조건이 하나도 없어도 된다. 부족한 조건은 Tool이 찾아 부분 판정한다.
    """
    # 아직 받지 않은 묶음은 키가 없거나 null이다. 빼면 Tool이 "모름"으로 본다
    tool_input = {
        to_snake(name): _snake_keys(conditions[name])
        for name in POLICY_GROUPS
        if conditions.get(name)
    }
    assumptions = [
        *_fill_birth_date(tool_input, evaluation_date),
        *_fill_tenure(tool_input),
        *_fill_single_insured(tool_input),
    ]
    tool_input["execution_context"] = {"evaluation_date": evaluation_date}
    return tool_input, assumptions


def needs_birthday(birth_year: int | None, evaluation_date: date) -> bool:
    """올해 만 30세가 되는 해에 태어났는지 본다. 생일이 지났는지에 따라 판정이 달라진다."""
    return birth_year is not None and evaluation_date.year - birth_year == EXEMPT_AGE


def _fill_birth_date(tool_input: dict[str, Any], evaluation_date: date) -> list[dict[str, Any]]:
    """출생연도만 알면 그해 12월 31일로 채운다. 생일에 따라 판정이 달라지면 비워 두고 묻는다.

    나이 기준은 출생연도만 본다. 월일은 국토부의 만 30세 기준에만 쓴다.
    """
    person = tool_input.get("person", {})
    year = person.pop("birth_year", None)  # Tool 입력에는 출생연도 칸이 없다
    if year is None or person.get("birth_date") or needs_birthday(year, evaluation_date):
        return []
    person["birth_date"] = date(year, 12, 31)
    return [
        {
            "path": "conditions.person.birthDate",
            "value": f"{year}-12-31",
            # [확인] 명세에 없는 코드다. 이름을 용현과 맞춘다
            "reason_code": "ADAPTER_DERIVED_BIRTH_YEAR",
        }
    ]


def _fill_tenure(tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    """지금 집에 월세를 내고 있으면 월세다. 반전세도 월세로 본다(명세 4.3절). 다시 묻지 않는다."""
    lease = tool_input.get("lease", {})
    if lease.get("tenure_type") or not lease.get("monthly_rent_krw"):
        return []
    lease["tenure_type"] = "MONTHLY_RENT"
    return [
        {
            "path": "conditions.lease.tenureType",
            "value": "MONTHLY_RENT",
            "reason_code": "ADAPTER_DERIVED_MONTHLY_RENT",
        }
    ]


def _fill_single_insured(tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    """혼자 살고 피부양자가 아니면 건강보험 기준 가구원 수와 소득도 본인 것이다(명세 4.2절).

    사용자가 직접 말한 값이 있으면 채우지 않는다.
    """
    income = tool_input.get("income", {})
    if (
        income.get("health_insurance_dependent") is not False
        or tool_input.get("household", {}).get("size") != 1
        or income.get("insured_household_size") is not None
        or income.get("insured_household_monthly_krw") is not None
    ):
        return []
    income["insured_household_size"] = 1
    income["insured_household_monthly_krw"] = income.get("household_monthly_krw")
    # 소득 금액은 적지 않는다. assumptions는 결과와 함께 저장된다(상태 설계서 2절)
    return [
        {
            "path": "conditions.income.insuredHouseholdSize",
            "value": 1,
            "reason_code": "ADAPTER_DERIVED_SINGLE_INSURED",
        }
    ]


def build_overrides(tool_input: dict[str, Any], supposed: dict[str, Any]) -> dict[str, Any]:
    """policy_judge_eligibility의 overrides(가정값)를 만든다. tool_input은 원래 조건의 입력이다.

    혼자 살고 본인만 건강보험에 들어 있으면 건강보험 기준 소득도 본인 소득이다. 함께 바꾸지 않으면
    서울시 기준은 예전 소득으로 판정한다.
    """
    overrides = dict(supposed)
    income = tool_input.get("income", {})
    own_income = supposed.get("conditions.income.householdMonthlyKrw")
    if (
        own_income is not None
        and tool_input.get("household", {}).get("size") == 1
        and income.get("health_insurance_dependent") is False
        and income.get("insured_household_size") == 1
    ):
        overrides["conditions.income.insuredHouseholdMonthlyKrw"] = own_income
    return overrides


# 지역추천 입력 이름과 state 경로 (docs/tools/housing_recommend_regions.md 4절)
HOUSING_PATHS = {
    "work_address": "conditions.work.address",
    "max_commute_minutes": "conditions.commute.maxMinutes",
    "max_deposit_krw": "conditions.budget.depositMaxKrw",
    "max_monthly_rent_krw": "conditions.budget.monthlyRentMaxKrw",
    "rent_types": "conditions.housing.rentTypes",
    "priorities": "conditions.preferences",
    "building_types": "conditions.housing.buildingTypes",
    "area_bands": "conditions.housing.areaBands",
}
MAX_PRIORITIES = 3


def _read_path(conditions: dict[str, Any], path: str) -> Any | None:
    """`conditions.budget.depositMaxKrw` 같은 경로의 값을 읽는다. 없으면 None."""
    value: Any = {"conditions": conditions}
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def housing_form_to_conditions(form: dict[str, Any]) -> dict[str, Any]:
    """지역추천 탭이 보낸 값(workAddress 등)을 대화 조건과 같은 모양으로 바꾼다.

    그래야 탭과 채팅이 같은 함수로 입력을 만들고 검사한다. 모르는 이름은 쓰지 않는다.
    """
    conditions: dict[str, Any] = {}
    for name, value in form.items():
        path = HOUSING_PATHS.get(to_snake(name))
        if path is None:
            continue
        _, *parents, last = path.split(".")
        target = conditions
        for key in parents:
            target = target.setdefault(key, {})
        target[last] = value
    return conditions


def build_housing_input(
    conditions: dict[str, Any], evaluation_date: date
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """housing_recommend_regions 입력과, 코드가 채운 값의 기록(assumptions)을 만든다.

    모르는 값은 키를 넣지 않는다. 필수 값이 빠졌는지는 find_missing_housing이 찾는다.
    """
    values = {name: _read_path(conditions, path) for name, path in HOUSING_PATHS.items()}
    # 0은 말한 값이라 남긴다. 빈 목록은 고르지 않은 것이라 뺀다
    tool_input = {name: value for name, value in values.items() if value not in (None, [])}
    if "priorities" in tool_input:
        # Tool은 3개까지 받는다. 앞에 있을수록 중요하다
        tool_input["priorities"] = tool_input["priorities"][:MAX_PRIORITIES]
    assumptions = _fill_rent_type(tool_input)
    tool_input["ranking_method"] = "WEIGHTED"  # 지금 Tool이 지원하는 유일한 방식
    tool_input["execution_context"] = {"evaluation_date": evaluation_date}
    return tool_input, assumptions


def _fill_rent_type(tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    """거래 유형은 말하지 않고 월세 상한만 말했으면 월세로 본다."""
    if "rent_types" in tool_input or not tool_input.get("max_monthly_rent_krw"):
        return []
    tool_input["rent_types"] = ["MONTHLY"]
    return [
        {
            "path": HOUSING_PATHS["rent_types"],
            "value": ["MONTHLY"],
            "reason_code": "ADAPTER_DERIVED_MONTHLY_RENT",
        }
    ]


def find_missing_housing(tool_input: dict[str, Any]) -> list[str]:
    """지역추천에 꼭 필요한데 빠진 조건의 state 경로를 찾는다. 다 있으면 []."""
    required = ["work_address", "max_commute_minutes", "max_deposit_krw", "rent_types"]
    if "MONTHLY" in tool_input.get("rent_types", []):
        required.append("max_monthly_rent_krw")
    return [HOUSING_PATHS[name] for name in required if name not in tool_input]


def build_notice_input(
    conditions: dict[str, Any], evaluation_date: date
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """policy_search_notices의 공고 목록(LIST_NOTICES) 입력을 만든다.

    conditions에는 이번 문장에서 말한 구만 들어온다. 구가 없으면 서울 전체를 찾는다.
    """
    tool_input = {
        "operation": "LIST_NOTICES",
        # Tool은 None을 받지 않는다. 빈 목록이 "서울 전체"다
        "district_codes": _read_path(conditions, "conditions.region.sigunguCodes") or [],
        "execution_context": {"evaluation_date": evaluation_date},
    }
    return tool_input, []
