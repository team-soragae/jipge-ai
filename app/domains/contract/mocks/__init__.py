"""M1 얇은 연결용 위험분석 목업 데이터. (담당: 화영)

OCR 없이 고정값만 돌려준다. 모든 값은 합성 데이터다.
실제 OCR 추출(#60)이 들어오면 이 모듈은 지운다.

- registry_extract.json : 등기부 업로드 후 문서 조회(GET /ai/v1/documents/{documentId}) 응답 목업.
  값은 RiskReportCard 목업(app/tools/mocks/contract_risk_report_card.json, PR #91)과 같은 매물이다.

호출하는 쪽이 값을 바꿔도 원본이 바뀌지 않도록 매번 새로 읽은 dict를 돌려준다.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_DIR = Path(__file__).parent

# 고정 시각을 쓰면 그 시각이 지난 뒤 화면이 만료(410)로 처리하므로, 조회할 때마다 지금부터 계산한다.
# [확인] 실제 추출값 보관 시간은 API 명세 v2.0·#60에서 정한다
MOCK_EXPIRES_IN = timedelta(hours=1)


def load_registry_extract() -> dict[str, Any]:
    """목업 OCR 추출값(문서 조회 응답)을 돌려준다. expiresAt은 지금부터 1시간 뒤다."""
    with (_DIR / "registry_extract.json").open(encoding="utf-8") as f:
        doc = json.load(f)
    doc["expiresAt"] = (datetime.now(UTC) + MOCK_EXPIRES_IN).isoformat(timespec="seconds")
    return doc
