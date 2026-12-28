"""/ai/v1 하위 라우터 모음.

모든 도메인 라우터를 미리 등록해 두었으므로, 각 담당자는 자신의
`app/domains/<도메인>/router.py`에 엔드포인트를 추가하기만 하면 됩니다.

도메인 단독 실행 라우터(/housing, /policy, /contract)는 Agent를 거치지 않고 기능을 바로 부르는
개발 확인용이라 로그인 검사가 없습니다. 그래서 운영(APP_ENV=prod)에서는 404로 막습니다(ai #133).
화면이 부르는 API(Agent 대화, 탭 실행, 계약 공개 API)는 막지 않습니다.
"""

from fastapi import APIRouter, Depends

from app.api import agent, runs
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.domains.contract.public_router import router as contract_public_router
from app.domains.contract.router import router as contract_router
from app.domains.housing.router import router as housing_router
from app.domains.policy.router import router as policy_router

api_router = APIRouter(prefix="/ai/v1")
api_router.include_router(agent.router)
api_router.include_router(runs.router)
# 계약 공개 API(/addresses, /documents)는 API 명세 경로라 도메인 라우터(/contract)와 따로 등록한다
api_router.include_router(contract_public_router)


def block_in_prod() -> None:
    """운영에서는 없는 주소처럼 404를 돌려준다.

    요청 본문을 읽기 전에 거절해서 계산이 돌지 않는다.
    """
    if get_settings().app_env == "prod":
        raise NotFoundError()


# 도메인 단독 실행 라우터. 새 엔드포인트를 추가해도 운영에서는 자동으로 막힌다
_dev_only = [Depends(block_in_prod)]
api_router.include_router(housing_router, dependencies=_dev_only)
api_router.include_router(policy_router, dependencies=_dev_only)
api_router.include_router(contract_router, dependencies=_dev_only)
