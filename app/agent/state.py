"""Agent 실행 상태 (초기 골격).

필드는 Agent 구현 과정에서 확장합니다.
"""

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.agent.schemas import Plan, TaskResult


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    plan: Plan | None
    task_results: dict[str, TaskResult]
