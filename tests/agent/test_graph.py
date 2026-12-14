from app.agent.graph import build_graph


def test_graph_compiles() -> None:
    assert build_graph() is not None
