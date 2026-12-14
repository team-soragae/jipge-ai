from app.tools.base import TOOL_NAME_PATTERN, Domain
from app.tools.registry import list_tools


def test_registry_loads_without_duplicates() -> None:
    tools = list_tools()

    assert len({t.name for t in tools}) == len(tools)


def test_registered_tools_follow_naming_rule() -> None:
    """각 도메인 TOOLS에 Tool이 추가되면 자동으로 검증됩니다."""
    for domain in Domain:
        for tool in list_tools(domain):
            assert TOOL_NAME_PATTERN.match(tool.name)
            assert tool.name.startswith(f"{domain.value}_")
