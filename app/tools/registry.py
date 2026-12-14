"""도메인별 `TOOLS`를 모아 이름으로 조회하는 Tool Registry.

새 도메인을 추가할 때만 `_load_tools()`에 한 줄을 추가합니다.
기존 도메인에 Tool을 추가할 때는 이 파일을 수정하지 않습니다.
"""

from functools import lru_cache

from langchain_core.tools import BaseTool

from app.tools.base import Domain


@lru_cache
def _load_tools() -> dict[str, BaseTool]:
    from app.domains.contract.tools import TOOLS as CONTRACT_TOOLS
    from app.domains.housing.tools import TOOLS as HOUSING_TOOLS
    from app.domains.policy.tools import TOOLS as POLICY_TOOLS

    registry: dict[str, BaseTool] = {}
    for tool in [*HOUSING_TOOLS, *POLICY_TOOLS, *CONTRACT_TOOLS]:
        if tool.name in registry:
            raise ValueError(f"중복된 Tool 이름: {tool.name}")
        registry[tool.name] = tool
    return registry


def list_tools(domain: Domain | None = None) -> list[BaseTool]:
    tools = _load_tools().values()
    if domain is None:
        return list(tools)
    return [t for t in tools if (t.metadata or {}).get("domain") == domain.value]


def get_tool(name: str) -> BaseTool:
    try:
        return _load_tools()[name]
    except KeyError as e:
        raise KeyError(f"등록되지 않은 Tool: {name}") from e
