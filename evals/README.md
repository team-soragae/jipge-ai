# AI 성능 평가 (evals)

## 기능 테스트와 AI 성능 평가의 차이

| 구분 | 기능 테스트 (`tests/`) | AI 성능 평가 (`evals/`) |
|---|---|---|
| 목적 | 코드가 **의도대로 동작하는가** (회귀 방지) | AI 결과가 **얼마나 정확하고 유용한가** (품질 측정) |
| 결과 | 통과 / 실패 | 지표 값 (정확도, 재현율, 지연 시간 등) |
| LLM·외부 API | 사용하지 않음 (Mock/Stub) | 실제 호출 |
| 실행 시점 | 모든 PR 전, 수시로 | 프롬프트·모델·로직 변경 시, 스프린트 단위 |
| 비용·시간 | 무료, 수 초 | API 비용 발생, 수 분 이상 |
| 실행 | `uv run pytest` | `uv run python -m evals.<영역>.run --dataset ...` |

## 담당 영역

| 디렉터리 | 평가 대상 | 담당 |
|---|---|---|
| `evals/agent/` | Agent 자체 및 통합 성능 (의도·조건 추출, Planning, Tool 선택, 응답 품질 등) | 소민 |
| `evals/housing/` | 지역 추천 및 주거비 계산 정확도 | 혜빈 |
| `evals/policy/` | 정책 검색 및 자격 판정 성능 | 용현 |
| `evals/contract/` | OCR 추출 및 계약 위험 분석 성능 | 화영 |
| `evals/common/` | 데이터셋 로드·결과 저장 공통 유틸 | 공통 (변경 시 소민 리뷰) |

각 담당자는 자기 디렉터리의 `datasets/`, `run.py`, 평가 지표를 독립적으로 관리합니다.
평가 지표와 목표 수치는 요구사항 정의서(NFR)를 기준으로 담당자가 정합니다.

## 디렉터리 구성

```
evals/<영역>/
├── run.py              # 평가 실행 진입점 (evaluate() 구현)
├── datasets/           # 평가 데이터셋 (.jsonl) — git 커밋
│   └── private/        # 재배포 제약이 있는 데이터 — git 제외
└── results/            # 실행 결과 (.json) — git 제외
```

## 실행 방법

```bash
uv run python -m evals.housing.run --dataset evals/housing/datasets/<파일>.jsonl --run-name baseline
```

결과는 `evals/<영역>/results/<시각>_<run-name>.json`에 저장됩니다.
결과 파일에는 실행 설정(`config`), 집계 지표(`metrics`), 케이스별 결과(`records`)가 담깁니다.

> 현재 각 `run.py`의 `evaluate()`는 구현되지 않은 상태(`NotImplementedError`)입니다.

## 데이터셋 규칙

- 형식은 JSON Lines(`.jsonl`)이며 한 줄에 평가 케이스 하나를 둡니다. 필드 구성은 영역별 담당자가 정합니다.
- **모든 Repository가 Public이므로 평가에는 합성·비식별 데이터만 사용합니다.**
  실제 개인정보(이름, 연락처, 주민등록번호 등), 실제 계약서·등기부 원본은 로컬을 포함해 평가 데이터로 사용하지 않습니다.
- `datasets/private/`(git 제외)는 개인정보가 없지만 라이선스상 재배포가 제한된 데이터에만 사용합니다.
  이 경우 데이터를 구하는 방법을 `datasets/` 안의 README에 남겨 다른 팀원이 재현할 수 있게 합니다.
- 데이터셋 출처와 생성 방법은 각 영역의 `datasets/` 안에 README로 남깁니다.

## 결과 공유

- `results/`는 git에 커밋하지 않습니다.
- 평가를 실행한 PR에는 사용한 데이터셋, 실행 설정, 주요 지표를 **PR 본문의 "테스트 및 검증 결과"** 에 적습니다.
- 스프린트별 평가 리포트의 보관 위치(jipge-docs 등)는 팀 합의 후 정합니다.
