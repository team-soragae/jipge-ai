# jipge-ai 문서 안내

- 작성일: 2026-12-17
- 상태: **초안**
- 대상: Agent·지역추천·지원정책·위험분석 담당자

이 폴더는 `jipge-ai`에서 함께 사용하는 기술 계약과 도메인 설계를 관리한다. 서비스 전체의 최상위 기준은 `jipge-docs`이며, 이 폴더는 AI 모듈 내부 구현과 협업에 필요한 내용을 구체화한다.

> 현재 구조와 Tool 구분은 요구사항 정의서, 정책정의서, AI 파이프라인 초안, 2026-12-10 담당자별 명세를 기준으로 소민이 먼저 배치한 제안이다. 확정안이 아니며, 실제 구현 책임과 맞지 않으면 담당자가 Tool 이름·개수·입출력·문서 구성을 수정하거나 통합·분리할 수 있다. 수정할 때는 이유와 영향받는 Task·문서를 함께 남긴다.
>
> 본문의 "~한다", "~를 따른다" 같은 문장은 제안 기준을 적은 것이며, 문서 상태가 `확정`이 되기 전까지는 구현 계약이 아니다.

## 문서 우선순위

문서가 충돌하면 다음 순서로 따른다.

1. `jipge-docs/requirements/집게-요구사항-정의서-v2.1.md`
2. `jipge-docs/requirements/집게-정책정의서-v2.1.md`
3. `jipge-docs/design/집게-API-명세서-v2.0.md`, `집게-테이블-정의서-v2.0.md`
4. `docs/tools/common-contract.md`
5. 도메인 문서와 Tool별 명세
6. `architecture/`, `agent/`의 초안

서비스 전체 구조(Spring·FastAPI·DB·SSE 흐름)는 `jipge-docs/architecture/집게-시스템-구성도-v2.2.md`를 본다. 이 폴더의 `architecture/`는 그 안에서 Agent 작업자가 하는 일만 다룬다.

상위 문서와 충돌하는 내용을 AI 레포에서 임의로 확정하지 않는다. 변경이 필요하면 `jipge-docs`에 변경 이유와 영향을 먼저 제안한다.

### 상위 문서에서 이미 정해진 것

아래는 담당자 검토 대상이 아니라 상위 문서의 결정을 옮긴 것이다.

| 내용 | 근거 |
| --- | --- |
| 정책 Tool은 판정(`judge_eligibility`)과 공고(`search_notices`, 공고 조회 + 자유 질문 RAG) 2개 | D-33 |
| 카드는 저장된 Tool 원본 결과(`analysis_results`, `result_id`)에서 코드로 일관되게 생성 | D-34, REQ-014, 테이블 정의서 11 |
| 위험분석 보고서 질문은 법령 근거와 함께 답함 | 정책정의서 v2.1 보고서 질문, NFR-005 |
| 업로드·추출값 확인·위험분석 실행은 채팅에서도 승인 절차를 건너뛸 수 없음 | REQ-042 |

여기서 `result_id`는 `analysis_results.id`인 `res_` 형식 ID다. `risk_analyses.id`를 별도의 `report_id`로 노출하지 않는다. 모든 Tool이 새 결과를 저장하는 것은 아니며, 기존 결과 조회와 법령 근거 검색은 ToolResult만 반환하고 신규 `analysis_results`는 생성하지 않는다.

### Tool 이름

이 폴더의 Tool 이름은 D-33의 이름에 공통 계약 명명 규칙(`<domain>_<verb>_<object>`)의 도메인 접두어를 붙인 것이다. 예: `judge_eligibility` → `policy_judge_eligibility`, `search_notices` → `policy_search_notices`.

### 결정 권한

| 구분 | 처리 |
| --- | --- |
| 요구사항·정책 | 고정 기준. 변경이 필요하면 `jipge-docs`에 이유와 영향 제안 |
| 공통 계약 핵심 규칙 | 소민과 영향받는 도메인 담당자 공동 확인 |
| 도메인 알고리즘·입출력 | 도메인 담당자가 수정 가능 |
| Task↔Tool 연결 | 소민과 해당 도메인 담당자 공동 확인 |
| 백엔드·프론트 인터페이스 | 해당 레포 담당자 확인 전 AI 문서에서 확정 금지 |

## 용어

| 용어 | 뜻 |
| --- | --- |
| Task | LLM이 고르는 사용자 작업 단위. 예: `RECOMMEND_REGIONS` |
| Tool | 담당자가 구현하는 도메인 함수. 예: `housing_recommend_regions` |
| Task 인자 | LLM이 채우는 최소 값. `user_id`·권한은 넣지 않음 |
| Tool 입력 | Adapter가 Task 인자·대화 조건·프로필·서버 정보를 합쳐 만든 실제 함수 입력 |
| Adapter | Task 인자를 Tool 입력으로, Tool 결과를 카드·LLM 요약으로 바꾸는 코드 |
| Runtime | 한 턴의 계획·실행·재시도·저장을 맡는 Agent 실행 코드 |
| ToolResult | Tool이 돌려주는 공통 결과. 공통 응답 형식(`status`·`data`·`missing_fields`·근거·버전)을 따름 |
| Card DTO | ToolResult에서 화면 표시용 필드만 골라 만든 카드 데이터 |
| LLM Summary | ToolResult에서 답변 생성에 필요한 최소 정보만 골라 LLM에 주는 요약 |
| allowlist | 허용한 항목만 통과시키는 목록. 목록에 없는 필드·Tool은 쓰지 않음 |
| snapshot | 실행 시작 시점에 고정한 규칙·데이터 버전. 재시도해도 같은 버전을 씀 |
| trace | 장애 추적·평가용 실행 기록. 개인정보는 남기지 않음 |
| reason code | 판정·결과의 이유를 나타내는 코드. 예: `POLICY_INCOME_UNKNOWN` |
| 원문 문단 | RAG가 공고문·법령에서 찾아온 근거 문단(passage) |

## 폴더 구조

```text
docs/
├── README.md
├── architecture/
│   ├── agent-runtime.md
│   └── result-flow.md
├── tools/
│   ├── common-contract.md
│   ├── housing_recommend_regions.md
│   ├── policy_judge_eligibility.md
│   ├── policy_search_notices.md
│   ├── contract_get_report.md
│   ├── contract_list_reports.md
│   └── contract_search_law.md
├── domains/
│   ├── housing.md
│   ├── policy.md
│   └── contract.md
└── agent/
    ├── task-catalog.md
    ├── prompt-policy.md
    └── agent-eval-design.md
```

| 폴더 | 역할 |
| --- | --- |
| `architecture/` | Agent 실행 순서와 결과 전달 구조 |
| `tools/` | Agent가 호출하는 기능별 입출력 계약 |
| `domains/` | 도메인 전체 책임, 규칙, 데이터, 미결 사항 |
| `agent/` | LLM이 고르는 Task와 Agent 행동·표현 규칙 |

## 담당자별 검토 범위

### 혜빈 — 지역추천

- `domains/housing.md`
- `tools/housing_recommend_regions.md`

확인할 내용:

- Tool을 하나로 유지하는 것이 적절한지
- 입력 조건·단위·필수값
- 규칙 기반과 LLM 재정렬 비교 방식
- 시세·통근·완화 제안 결과 구조

### 용현 — 지원정책

- `domains/policy.md`
- `tools/policy_judge_eligibility.md`
- `tools/policy_search_notices.md`

확인할 내용:

- 정책 Tool 2개 구성은 D-33 결정을 따른다. `policy_search_notices` 안의 operation 구성과 입력 구조만 검토한다
- 고정 판정 근거와 자유 질문 RAG의 구분
- 주거비 비교를 판정 결과에 포함하는 방식. 탭 실행 `compare_housing_cost`는 같은 로직을 재사용하는 탭 진입점으로 정함(용현 리뷰)
- 정책 enum·reason code·누락 정보 처리

### 화영 — 위험분석·계약

- `domains/contract.md`
- `tools/contract_get_report.md`
- `tools/contract_search_law.md`
- `tools/contract_list_reports.md` (P1 후보, 지금 검토하지 않아도 됨)

P0 계약 Tool은 보고서 조회(`contract_get_report`)와 법령 검색(`contract_search_law`) 두 개로 제안한다. 개인 보고서와 공개 법령 데이터는 출처와 개인정보 범위가 달라 나눴다. `contract_list_reports`(채팅 이력 목록)는 요구사항에 없는 기능이라 P1 후보로 두었다.

다음은 담당자가 변경할 수 있다.

- 보고서 질문에 필요한 상세 필드와 마스킹 범위
- 일반 법령 질문(보고서와 무관한 질문)까지 `contract_search_law` 범위를 넓힐지
- Tool 이름과 출력 필드를 실제 구현에 맞게 변경
- 위험 등급 enum: 공통 계약은 테이블 정의서 값(`NO_SIGNAL/CHECK_NEEDED/SIGNAL`, 항목 결과는 `UNKNOWN` 추가)으로 맞춤. 도메인 문서·Tool 명세의 예시는 담당자가 OCR·위험분석 설계서 기준으로 수정

업로드·OCR·추출값 확인·위험분석 실행은 사용자 확인 절차가 있으므로 Agent Tool에서 제외했다. 이 판단도 실제 흐름과 다르면 의견을 남긴다.

### 소민 — Agent·공통 계약

- `tools/common-contract.md`
- `architecture/agent-runtime.md`
- `architecture/result-flow.md`
- `agent/task-catalog.md`
- `agent/prompt-policy.md`
- `agent/agent-eval-design.md`

담당 역할:

- Task와 Tool 연결
- Tool Adapter와 공통 결과 계약
- ToolResult → Card DTO → LLM Summary 변환
- 실행·오류·재시도·버전 처리
- 복합 요청 결과 통합

### 현식 — 연계 인터페이스 확인

AI 문서 리뷰의 주담당은 아니지만 다음 가정이 현재 백엔드 인터페이스와 맞는지 확인한다.

- 인증된 사용자 context 전달 방식
- 대화 state·version과 완료·실패 보고 방식
- 보고서 조회용 내부 API 추가: `GET /internal/v1/results/{resultId}?memberId=` (서비스 토큰, 본인 결과가 아니면 404). FastAPI는 `jipge_back` 스키마를 직접 읽지 않으므로 이 경로가 필요하다. 상세는 `tools/contract_get_report.md` 5절

위 내부 API 하나를 제외하면 이번 문서 PR은 백엔드 구현 변경을 요청하지 않는다. 현재 제공되지 않는 기능은 후속 합의 항목으로 남긴다.

## 공통 검토 방법

도메인 확인 항목 대부분은 12/18 마감인 지역추천·정책 판정·OCR·위험분석 설계서에 원래 들어갈 내용이다. 담당자는 이 폴더를 따로 채우지 않아도 되고, 설계서에 적으면 소민이 이 폴더의 명세에 옮긴다. 설계서에 없는 Tool 고유 항목만 이 폴더에 직접 의견을 남긴다.

미결 항목은 모두 `[담당자 확인 필요]`로 표시한다. `grep -rn "담당자 확인 필요" docs/`로 모아 볼 수 있다.

각 담당자는 본인 문서에서 다음을 확인한다.

- Tool 이름과 개수가 실제 구현 책임에 맞는가
- 통합하거나 추가로 분리해야 하는 Tool이 있는가
- 입력 필드의 출처·타입·단위가 맞는가
- 출력의 수치·판정·근거가 충분한가
- Card DTO와 LLM에 전달하면 안 되는 정보는 무엇인가
- 오류·부분 결과·결과 없음 처리가 적절한가
- 공통 계약에서 도메인 특성과 맞지 않는 규칙이 있는가

리뷰 결과는 다음 형식으로 남긴다.

- `유지`: 현재 초안을 그대로 사용
- `수정`: 바꿀 내용과 이유
- `통합`: 합칠 Tool과 이유
- `분리`: 새 책임과 분리 이유
- `보류`: 추가 논의가 필요한 항목과 결정 주체

## 문서 상태

| 상태 | 의미 |
| --- | --- |
| `초안` | 작성자가 기존 문서를 기준으로 먼저 정리함 |
| `검토 중` | 담당자가 입력·출력·책임을 확인 중 |
| `확정` | 담당자와 공통 계약 담당자가 승인함 |
| `P1 후보` | P0 범위가 아니며 지금 검토하지 않음 |

문서가 `확정`되기 전에는 구현 계약으로 강제하지 않는다.

Tool 명세를 `확정`으로 바꾸는 기준은 다음 세 가지다.

- 최상위 입력·출력 필드의 타입·필수 여부·단위
- 도메인 상태와 reason code 목록
- 정상·부족 정보(또는 결과 없음)·오류 예시 3개

중첩 모델의 필드별 상세는 구현하면서 Pydantic 모델을 기준으로 관리하고, 문서는 모델 위치만 링크한다. Card DTO·LLM Summary 필드 경로는 소민이 Adapter 구현 때 작성한다.

## 통합 결정 목록

| ID | 결정 | 담당 | 영향 문서 | 차단 여부 |
| --- | --- | --- | --- | --- |
| AI-DOC-01 | 지역추천 면적 코드·금리·통근 캐시 → 지역추천 설계서 v1.0대로 정함(면적 4구간 목록, 정기예금 금리, 500m 격자·30일). 평가 지표만 남음(평가 데이터셋 작업) | 혜빈 | housing domain/tool | 평가 지표만 P1 비교 전 필요 |
| AI-DOC-02 | P0 정책 ID·입력·reason code·근거·중복 수혜 순서 | 용현 | policy domain/tools | 구현 전 필요 |
| AI-DOC-03 | 보고서 질문 상세 필드·마스킹 범위, 일반 법령 질문 지원 여부 | 화영 | contract domain/tools | 구현 전 필요 |
| AI-DOC-04 | 보고서 조회용 내부 API `GET /internal/v1/results/{resultId}?memberId=` 추가 | 현식·소민 | contract_get_report | 구현 전 필요 |
| AI-DOC-05 | Task 상태·Task→Tool mapping 최종안 | 소민·도메인 담당 | runtime, task catalog | 통합 전 필요 |
| AI-DOC-06 | 탭 실행 `compare_housing_cost`와 `policy_judge_eligibility` 주거비 비교의 관계 → 재사용 탭 진입점, 별도 명세 없음(정함, 용현 리뷰) | 용현 | common-contract 7.3, policy | 해결 |
