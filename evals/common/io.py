"""평가 데이터셋 로드 및 평가 결과 저장 공통 유틸.

- 데이터셋 형식: JSON Lines (.jsonl), 한 줄에 한 개의 평가 케이스
- 결과 저장 위치: evals/<영역>/results/<YYYYmmdd-HHMMSS>_<실행명>.json (git 제외)
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent.parent


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def save_result(
    area: str,
    run_name: str,
    metrics: dict[str, Any],
    records: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    """평가 결과를 저장하고 저장 경로를 반환합니다.

    Args:
        area: 평가 영역 디렉터리명 (agent, housing, policy, contract)
        run_name: 실행 식별 이름 (예: baseline, prompt-v2)
        metrics: 집계 지표 (예: {"accuracy": 0.9})
        records: 케이스별 결과 (개인정보 포함 금지)
        config: 재현을 위한 실행 설정 (모델명, 프롬프트 버전, 데이터셋 경로 등)
    """
    out_dir = EVALS_DIR / area / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"{timestamp}_{run_name}.json"
    payload = {
        "area": area,
        "run_name": run_name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "config": config or {},
        "metrics": metrics,
        "records": records or [],
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path
