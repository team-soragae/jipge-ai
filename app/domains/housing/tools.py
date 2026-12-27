"""지역 추천 Agent Tool 목록. (ai #41, 담당: 혜빈)

service 함수를 `make_tool()`로 감싸 TOOLS에 추가합니다. 사용법은 app/tools/base.py 참고.
Tool 함수는 인자가 입력 모델 하나여야 해서, 여기서 DB 연결과 Valkey를 열어 service에 넘긴다
(AGENTS.md 3절: Valkey는 진입점에서 받아 도메인 함수에 넘긴다).
"""

from langchain_core.tools import BaseTool

from app.clients.valkey import get_valkey
from app.db.session import get_engine
from app.domains.housing.schemas import HousingRecommendRequest, HousingRecommendResult
from app.domains.housing.service import recommend_regions
from app.tools.base import Domain, make_tool


async def housing_recommend_regions(req: HousingRecommendRequest) -> HousingRecommendResult:
    """DB 연결을 하나 열어 추천을 계산한다. 읽기만 하므로 커밋하지 않는다."""
    async with get_engine().connect() as conn:
        return await recommend_regions(conn, get_valkey(), req)


TOOLS: list[BaseTool] = [
    make_tool(
        housing_recommend_regions,
        name="housing_recommend_regions",
        description=(
            "직장 위치·예산·통근 조건에 맞는 서울 동네(법정동)를 최대 5곳 추천합니다. "
            "동마다 예상 통근 시간, 대표 시세, 추천 이유(강점)를 돌려주고, "
            "결과가 없으면 바꿔 볼 조건을 제안합니다. "
            "직장 위치는 지하철역이나 동 이름(구를 붙여도 됨)으로 받습니다."
        ),
        domain=Domain.HOUSING,
    ),
]
