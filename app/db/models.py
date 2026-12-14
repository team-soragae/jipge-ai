"""Alembic 자동 생성이 모든 모델을 인식하도록 도메인 모델을 한곳에서 import 합니다.

3개 도메인은 미리 등록되어 있으므로, 각 담당자는 자신의 `models.py`에 모델을 추가하기만 하면 됩니다.
새 도메인을 추가할 때만 이 파일에 한 줄을 추가합니다.
"""

from app.db.base import Base
from app.domains.contract import models as contract_models  # noqa: F401
from app.domains.housing import models as housing_models  # noqa: F401
from app.domains.policy import models as policy_models  # noqa: F401

metadata = Base.metadata
