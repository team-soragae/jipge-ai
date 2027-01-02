"""대화 조건으로 Tool을 실행하고 결과를 정리한다. (Part: 에이전트 / 담당: 소민)

Tool이 실패하면 예외를 그대로 올린다. 실패를 빈 결과로 바꾸지 않는다.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic.alias_generators import to_camel, to_snake
from pydantic_core import to_jsonable_python

from app.agent.tool_inputs import (
    HOUSING_PATHS,
    build_housing_input,
    build_notice_input,
    build_overrides,
    build_policy_input,
    find_missing_housing,
)
from app.core.exceptions import ExternalAPIError, JipgeError
from app.schemas.tool_result import MissingField, ResultBasis, ToolResult, ToolResultStatus
from app.tools.registry import get_tool

KST = timezone(timedelta(hours=9))

# Tool 이름 → 입력 만드는 함수. Tool을 늘릴 때 여기에 한 줄 더한다
INPUT_BUILDERS: dict[str, Callable[[dict[str, Any], date], tuple[dict[str, Any], list]]] = {
    "housing_recommend_regions": build_housing_input,
    "policy_judge_eligibility": build_policy_input,
    "policy_search_notices": build_notice_input,
}
# 꼭 필요한 조건이 있는 Tool. 정책 판정은 조건이 없어도 부분 판정을 해서 여기 없다
MISSING_FINDERS: dict[str, Callable[[dict[str, Any]], list[str]]] = {
    "housing_recommend_regions": find_missing_housing,
}
# 부족한 조건의 코드 (housing_recommend_regions 명세 9절)
MISSING_REASON_CODES = {
    "conditions.work.address": "HOUSING_WORK_ADDRESS_REQUIRED",
    "conditions.commute.maxMinutes": "HOUSING_COMMUTE_REQUIRED",
    "conditions.budget.depositMaxKrw": "HOUSING_DEPOSIT_REQUIRED",
    "conditions.budget.monthlyRentMaxKrw": "HOUSING_MONTHLY_RENT_REQUIRED",
    # [확인] 명세 9절 표에 거래 유형이 없다. 혜빈과 이름을 맞춘다
    "conditions.housing.rentTypes": "HOUSING_RENT_TYPE_REQUIRED",
}
# 저장하는 입력에서 빼는 묶음. 소득·자산 원값은 저장하지 않는다(공통 계약 7.4절)
# 계약은 구간값 저장을 허용하지만 구간 기준이 아직 없어 묶음째 뺀다
PRIVATE_GROUPS = {"income", "origin_household", "asset"}
NOTICE_TEXT_TIMEOUT_SECONDS = 20.0
LAW_TIMEOUT_SECONDS = 12.0  # 다시 부르는 시간까지. 넘으면 법령 없이 답한다


class InvalidConditionError(JipgeError):
    """Tool이 받을 수 없는 조건이 있음. detail.paths에 state 경로만 담는다. 값은 담지 않는다."""

    status_code = 422
    code = "INVALID_CONDITION"
    message = "사용할 수 없는 조건이 있습니다."


@dataclass(frozen=True)
class ToolRun:
    """Tool 실행 한 번의 결과."""

    result: dict[str, Any]  # ToolResult(JSON 모양). 카드와 완료 보고 output에 쓴다
    saved_input: dict[str, Any]  # 완료 보고 input에 쓴다. 소득·자산은 없다
    called: bool  # False면 조건이 부족해 Tool을 부르지 않았다. 카드도 저장도 하지 않는다


def today_kst() -> date:
    """판정·추천 기준일. 서버 시간대와 상관없이 한국 날짜다."""
    return datetime.now(KST).date()


async def run_tool(
    tool_name: str,
    conditions: dict[str, Any],
    evaluation_date: date,
    supposed: dict[str, Any] | None = None,
) -> ToolRun:
    """조건으로 입력을 만들어 Tool을 부른다. 꼭 필요한 조건이 없으면 부르지 않는다.

    supposed는 가정한 {state 경로: 값}이다. 정책 판정만 받는다.
    """
    tool_input, assumptions = INPUT_BUILDERS[tool_name](conditions, evaluation_date)
    if supposed:
        tool_input["overrides"] = build_overrides(tool_input, supposed)
    find_missing = MISSING_FINDERS.get(tool_name)
    missing = find_missing(tool_input) if find_missing else []

    if missing:
        result = _need_more_info(missing, evaluation_date)
    else:
        tool = get_tool(tool_name)
        _check_input(tool.args_schema, tool_input)
        result = (await tool.ainvoke(tool_input)).model_dump(mode="json")
    # 코드가 채운 값도 Tool이 쓴 기본값과 함께 남긴다
    result["assumptions"] = [*assumptions, *result["assumptions"]]

    saved_input = {name: v for name, v in tool_input.items() if name not in PRIVATE_GROUPS}
    if supposed:
        # 가정한 소득·자산도 원값이라 저장하지 않는다
        saved_input["overrides"] = {
            path: v
            for path, v in tool_input["overrides"].items()
            if to_snake(path.split(".")[1]) not in PRIVATE_GROUPS
        }
    return ToolRun(result, to_jsonable_python(saved_input), called=not missing)


async def search_notice_text(question: str, top_k: int, evaluation_date: date) -> ToolRun:
    """공고 자료에서 질문과 비슷한 문단을 찾는다. 대화 조건은 쓰지 않는다.

    Tool은 한도 초과(429)에 최대 165초까지 다시 시도한다. 턴 제한보다 길어 먼저 멈춘다.
    """
    tool = get_tool("policy_search_notices")
    tool_input = {
        "operation": "SEARCH_PASSAGES",
        "question": question,
        "top_k": top_k,
        "execution_context": {"evaluation_date": evaluation_date},
    }
    _check_input(tool.args_schema, tool_input)
    async with asyncio.timeout(NOTICE_TEXT_TIMEOUT_SECONDS):
        result = (await tool.ainvoke(tool_input)).model_dump(mode="json")
    # 질문은 사용자 원문이라 기록에 남기지 않는다
    saved_input = {name: value for name, value in tool_input.items() if name != "question"}
    return ToolRun(result, to_jsonable_python(saved_input), called=True)


async def get_risk_report(
    report_id: str, sections: list[str], member_id: str, evaluation_date: date
) -> ToolRun:
    """저장된 위험분석 보고서에서 필요한 부분만 가져온다. 본인 보고서인지는 Spring이 확인한다."""
    tool_input = {
        "source_result_id": report_id,
        "requested_sections": sections,
        "auth_context": {"member_id": member_id},
        "execution_context": {"evaluation_date": evaluation_date},
    }
    result = await _read_with_retry("contract_get_report", tool_input)
    saved_input = {name: value for name, value in tool_input.items() if name != "auth_context"}
    return ToolRun(result, to_jsonable_python(saved_input), called=True)


async def search_law(question: str, evaluation_date: date) -> ToolRun:
    """질문과 가까운 법령 조항을 찾는다. 관련이 적어도 5개를 주므로 쓸지는 LLM이 고른다."""
    tool_input = {"question": question, "execution_context": {"evaluation_date": evaluation_date}}
    async with asyncio.timeout(LAW_TIMEOUT_SECONDS):
        result = await _read_with_retry("contract_search_law", tool_input)
    # 질문은 사용자 원문이라 기록에 남기지 않는다
    saved_input = {name: value for name, value in tool_input.items() if name != "question"}
    return ToolRun(result, to_jsonable_python(saved_input), called=True)


async def _read_with_retry(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    """읽기만 하는 Tool을 부른다. 일시 오류면 한 번만 다시 부른다(두 Tool 명세 10절)."""
    tool = get_tool(tool_name)
    _check_input(tool.args_schema, tool_input)
    try:
        result = await tool.ainvoke(tool_input)
    except ExternalAPIError:
        result = await tool.ainvoke(tool_input)
    return result.model_dump(mode="json")


def _check_input(input_model: type[BaseModel], tool_input: dict[str, Any]) -> None:
    """Tool의 입력 모델로 조건을 미리 검사한다.

    pydantic 오류 문구에는 사용자가 말한 값이 들어 있다. 로그에 남지 않게 경로만 담은 오류로
    바꾸고, `from None`으로 원래 오류를 떼어 낸다(common.md 6절).
    """
    try:
        input_model(**tool_input)
    except ValidationError as error:
        names = [[str(part) for part in e["loc"] if isinstance(part, str)] for e in error.errors()]
        paths = [
            HOUSING_PATHS.get(name[0]) or ".".join(["conditions", *map(to_camel, name)])
            for name in names
            if name
        ]
        raise InvalidConditionError(detail={"paths": list(dict.fromkeys(paths))}) from None


def _need_more_info(paths: list[str], evaluation_date: date) -> dict[str, Any]:
    """Tool을 부르지 않고 만드는 "정보 더 필요" 결과(공통 계약 5.2절)."""
    return ToolResult[None](
        status=ToolResultStatus.NEED_MORE_INFO,
        data=None,
        missing_fields=[
            MissingField(path=path, reason_code=MISSING_REASON_CODES[path]) for path in paths
        ],
        warnings=[],
        assumptions=[],
        basis=ResultBasis(evaluation_date=evaluation_date),
        rule_version=None,
        data_version=None,
    ).model_dump(mode="json")
