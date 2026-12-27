"""/ai/v1 하위 라우터 모음.

모든 도메인 라우터를 미리 등록해 두었으므로, 각 담당자는 자신의
`app/domains/<도메인>/router.py`에 엔드포인트를 추가하기만 하면 됩니다.
"""

from fastapi import APIRouter

from app.api import agent, runs
from app.domains.contract.public_router import router as contract_public_router
from app.domains.contract.router import router as contract_router
from app.domains.housing.router import router as housing_router
from app.domains.policy.router import router as policy_router

api_router = APIRouter(prefix="/ai/v1")
api_router.include_router(agent.router)
api_router.include_router(runs.router)
# 계약 공개 API(/addresses, /documents)는 API 명세 경로라 도메인 라우터(/contract)와 따로 등록한다
api_router.include_router(contract_public_router)
api_router.include_router(housing_router)
api_router.include_router(policy_router)
api_router.include_router(contract_router)
