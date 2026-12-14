import pytest
from pydantic import BaseModel, Field

from app.tools.base import Domain, make_tool


class _EchoInput(BaseModel):
    text: str = Field(description="입력 텍스트")


class _EchoOutput(BaseModel):
    text: str


async def _echo(req: _EchoInput) -> _EchoOutput:
    return _EchoOutput(text=req.text)


def test_make_tool_uses_input_model_as_args_schema() -> None:
    tool = make_tool(_echo, name="housing_echo", description="echo", domain=Domain.HOUSING)

    assert tool.name == "housing_echo"
    assert tool.args_schema is _EchoInput
    assert tool.metadata == {"domain": "housing"}


@pytest.mark.anyio
async def test_tool_invocation_returns_output_model() -> None:
    tool = make_tool(_echo, name="housing_echo", description="echo", domain=Domain.HOUSING)

    result = await tool.ainvoke({"text": "hello"})

    assert result == _EchoOutput(text="hello")


@pytest.mark.parametrize("name", ["echo", "policy_echo", "housing-echo", "Housing_Echo"])
def test_invalid_tool_name_is_rejected(name: str) -> None:
    with pytest.raises(ValueError):
        make_tool(_echo, name=name, description="echo", domain=Domain.HOUSING)


def test_sync_function_is_rejected() -> None:
    def sync_fn(req: _EchoInput) -> _EchoOutput:
        return _EchoOutput(text=req.text)

    with pytest.raises(TypeError):
        make_tool(sync_fn, name="housing_echo", description="echo", domain=Domain.HOUSING)  # type: ignore[arg-type]
