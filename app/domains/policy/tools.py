"""주거지원 정책 검색 · 자격 판정 Agent Tool 목록. (담당: 용현)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
"""

from langchain_core.tools import BaseTool

from app.domains.policy.service import policy_judge_eligibility, policy_search_notices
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
    make_tool(
        policy_search_notices,
        name="policy_search_notices",
        description=(
            "공공임대·지원정책 공고를 찾습니다. "
            "LIST_NOTICES: district_codes(서울 구 시군구 코드)의 모집 중·30일 안 시작 공고를 "
            "구별 최대 3건 돌려주고, 없으면 최근 공고와 다음 모집 예상 달을 돌려줍니다. "
            "SEARCH_PASSAGES: 청년월세 공고문·FAQ·매뉴얼에서 질문과 관련된 원문 문단을 찾습니다. "
            "question에는 개인정보 없이 완결된 질문을 넣습니다"
            "(예: 군 복무 기간만큼 연령 상한을 늘려 주나요?). "
            "돌려준 공고·문단에 없는 내용은 답하지 않습니다."
        ),
        domain=Domain.POLICY,
    ),
]
