"""주거 유형 비교 · 지역 추천 · 주거비 계산 Agent Tool 목록. (담당: 혜빈)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
"""

from langchain_core.tools import BaseTool

TOOLS: list[BaseTool] = []
