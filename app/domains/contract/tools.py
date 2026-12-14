"""계약 서류 OCR · 위험 분석 Agent Tool 목록. (담당: 화영)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
"""

from langchain_core.tools import BaseTool

TOOLS: list[BaseTool] = []
