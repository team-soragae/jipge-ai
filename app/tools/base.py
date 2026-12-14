"""도메인 기능을 Agent Tool로 노출하기 위한 공통 규약.

규칙
1. 도메인 기능은 `async def fn(req: <입력 Pydantic 모델>) -> <출력 Pydantic 모델>` 형태로
   `domains/<도메인>/service.py`에 작성합니다. (LangChain/LangGraph에 의존하지 않음)
2. `domains/<도메인>/tools.py`에서 `make_tool()`로 감싸 `TOOLS` 리스트에 추가합니다.
3. Tool 이름은 `<도메인>_<동작>` 형식의 snake_case입니다. (예: housing_recommend_regions)
   여러 LLM 제공사의 Tool 이름 제약을 만족하도록 영문 소문자, 숫자, `_`만 사용합니다.
4. 실패 시 `app.core.exceptions`의 예외를 raise 합니다.
   부분 실패 처리(재시도, skip, 사용자 안내)는 Agent 실행 노드가 담당합니다.

사용 예시
    # domains/housing/tools.py
    from app.domains.housing.service import recommend_regions
    from app.tools.base import Domain, make_tool

    TOOLS = [
        make_tool(
            recommend_regions,
            name="housing_recommend_regions",
            description="사용자 조건에 맞는 거주 지역을 추천합니다.",
            domain=Domain.HOUSING,
        ),
    ]
"""

import inspect
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any, get_type_hints

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel

TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class Domain(StrEnum):
    """Agent가 호출할 수 있는 도메인. GitHub Projects의 Part 필드와 대응합니다."""

    HOUSING = "housing"  # Part: 추천
    POLICY = "policy"  # Part: 정책
    CONTRACT = "contract"  # Part: 계약


def make_tool(
    func: Callable[[Any], Awaitable[BaseModel]],
    *,
    name: str,
    description: str,
    domain: Domain,
) -> BaseTool:
    """도메인 서비스 함수를 LangChain Tool로 변환합니다.

    입력 Pydantic 모델이 그대로 Tool의 인자 스키마가 되므로,
    모델의 Field `description`이 LLM에 전달되는 인자 설명이 됩니다.
    """
    if not inspect.iscoroutinefunction(func):
        raise TypeError(f"{func.__name__}: Tool 함수는 async def 여야 합니다.")
    if not TOOL_NAME_PATTERN.match(name) or not name.startswith(f"{domain.value}_"):
        raise ValueError(
            f"Tool 이름 '{name}'은 '{domain.value}_<동작>' snake_case 형식이어야 합니다."
        )

    params = list(inspect.signature(func).parameters)
    hints = get_type_hints(func)
    input_model = hints.get(params[0]) if len(params) == 1 else None
    if not (inspect.isclass(input_model) and issubclass(input_model, BaseModel)):
        raise TypeError(f"{func.__name__}: 인자는 Pydantic 모델 1개여야 합니다.")

    async def _run(**kwargs: Any) -> BaseModel:
        return await func(input_model(**kwargs))

    return StructuredTool.from_function(
        coroutine=_run,
        name=name,
        description=description,
        args_schema=input_model,
        metadata={"domain": domain.value},
    )
