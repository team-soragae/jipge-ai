"""M1 목업 Tool 결과 읽기 (임시). (Part: 에이전트 / 담당: 소민)

app/tools/mocks/<tool_name>.json을 읽어 ToolResult(dict)로 돌려준다.
담당자가 실제 Tool을 Registry에 연결하면 이 파일과 mocks/ 폴더를 지운다.
"""

import json
from pathlib import Path
from typing import Any

MOCKS_DIR = Path(__file__).parent / "mocks"


def load_mock_result(tool_name: str) -> dict[str, Any]:
    """mocks/<tool_name>.json을 읽어 ToolResult(dict)로 돌려준다."""
    path = MOCKS_DIR / f"{tool_name}.json"
    return json.loads(path.read_text(encoding="utf-8"))
