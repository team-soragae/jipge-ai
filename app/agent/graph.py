"""Agent StateGraph 조립 (Placeholder).

현재는 의존성과 실행 환경 검증을 위한 단일 노드 그래프입니다.
실제 노드(guardrail → analyze → plan → execute → respond)는 Agent 구현 시 교체합니다.
"""

from langgraph.graph import END, START, StateGraph

from app.agent.state import AgentState


async def _placeholder(_: AgentState) -> dict:
    return {}


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("placeholder", _placeholder)
    graph.add_edge(START, "placeholder")
    graph.add_edge("placeholder", END)
    return graph.compile()
