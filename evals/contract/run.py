"""OCR 추출 및 계약 위험 분석 성능 평가 실행 진입점. (담당: 화영)

실행: uv run python -m evals.contract.run --dataset evals/contract/datasets/<파일>.jsonl

TODO(화영): 평가 지표와 evaluate() 구현
"""

import argparse
from typing import Any

from evals.common.io import load_jsonl, save_result

AREA = "contract"


def evaluate(cases: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """케이스별로 대상 기능을 실행하고 (집계 지표, 케이스별 결과)를 반환합니다."""
    raise NotImplementedError("contract 평가 로직이 아직 구현되지 않았습니다.")


def main() -> None:
    parser = argparse.ArgumentParser(description="OCR 추출 및 계약 위험 분석 성능 평가")
    parser.add_argument("--dataset", required=True, help="평가 데이터셋 경로 (.jsonl)")
    parser.add_argument("--run-name", default="manual", help="결과 파일에 붙일 실행 이름")
    args = parser.parse_args()

    cases = load_jsonl(args.dataset)
    metrics, records = evaluate(cases)
    out = save_result(AREA, args.run_name, metrics, records, config={"dataset": args.dataset})
    print(f"metrics={metrics}")
    print(f"saved: {out}")


if __name__ == "__main__":
    main()
