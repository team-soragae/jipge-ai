"""주거지원 정책 검색 · 자격 판정 Agent Tool 목록. (담당: 용현)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
"""

from langchain_core.tools import BaseTool

TOOLS: list[BaseTool] = []
