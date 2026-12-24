"""주거지원 정책 검색 · 자격 판정 Agent Tool 목록. (담당: 용현)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
"""

from langchain_core.tools import BaseTool

from app.domains.policy.service import policy_judge_eligibility
from app.tools.base import Domain, make_tool

TOOLS: list[BaseTool] = [
    make_tool(
        policy_judge_eligibility,
        name="policy_judge_eligibility",
        description=(
            "국토부·서울시 청년월세 지원 자격을 규칙으로 판정합니다. "
            "정책별 조건 결과, 예상 지원액, 주거비 비교, 부족한 정보를 돌려줍니다. "
            "모르는 값은 null로 둡니다."
        ),
        domain=Domain.POLICY,
    ),
]
