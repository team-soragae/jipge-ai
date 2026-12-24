# Agent Task 카탈로그 초안

- 작성일: 2026-12-17
- 상태: **초안**
- 담당: 소민

Task는 LLM이 선택하는 사용자 작업 단위이고, Tool은 담당자가 구현하는 도메인 함수다. 하나의 Task가 여러 Tool을 실행할 수 있고 여러 Task가 하나의 Tool을 공유할 수 있다.

> 아래 연결은 AI 파이프라인 초안을 기준으로 먼저 배치한 제안이다. 담당자는 Tool 이름·개수·연결이 실제 구현과 다르면 수정할 수 있다. 단, 정책 Tool 2개 구성(D-33)과 보고서 질문의 법령 근거(정책정의서 v2.1)는 상위 문서의 결정이다.

## Task 목록

| Task | LLM 인자 | 실행 Tool | 필수 state | 회원 전용 | 상태 변경 |
| --- | --- | --- | --- | --- | --- |
| `RECOMMEND_REGIONS` | `priorities` | `housing_recommend_regions` | 직장, 통근, 보증금, 거래유형, 월세 선택 시 월세 상한 | 아니요 | 실제 조건 반영 |
| `JUDGE_ELIGIBILITY` | `policy_ids` | `policy_judge_eligibility` | 없음, 부분 판정 가능 | 아니요 | 실제 조건 반영 |
| `SIMULATE_ELIGIBILITY` | `policy_ids`, `overrides` | `policy_judge_eligibility` | 기준 조건 또는 이전 판정 | 아니요 | 변경 안 함 |
| `FIND_NOTICES` | `district_codes` | `policy_search_notices` | 없음, 비면 서울 전체 | 아니요 | 변경 안 함 |
| `SEARCH_NOTICE_TEXT` | `question`, `policy_ids` | `policy_search_notices` | 없음 | 아니요 | 변경 안 함 |
| `START_RISK_ANALYSIS` | 없음 | 없음. 입력 카드(RiskReviewCard)만 보낸다 | 없음 | 예 | 변경 안 함 |
| `ASK_RISK_REPORT` | `result_id`, `question` | `contract_get_report` + `contract_search_law` (병렬) | `result_id` | 예 | 변경 안 함 |

### P1 후보

| Task | LLM 인자 | 실행 Tool | 비고 |
| --- | --- | --- | --- |
| `LIST_RISK_REPORTS` | 없음 | `contract_list_reports` | 요구사항에 채팅 이력 목록이 없다. P0에서는 위험분석 이력 화면(S08)과 대화 카드로 보고서를 고른다 |

## 선택 규칙

- 비회원에게는 회원 전용 Task를 제공하지 않는다.
- 이미 있는 결과로 답할 수 있으면 Tool을 다시 실행하지 않는다.
- 사용자가 실제 조건을 바꾸는 요청과 What-if를 구분한다.
- 공고 근거 자유 질문은 `SEARCH_NOTICE_TEXT`, 정책 판정은 `JUDGE_ELIGIBILITY`다.
- 위험분석 실행은 Task가 아니다. 업로드·검토·실행 버튼 흐름을 따른다(REQ-042).
- 위험분석을 하고 싶다는 요청은 `START_RISK_ANALYSIS`로 입력 카드만 보낸다. Tool을 실행하지 않고 분석을 시작하지도 않는다. 회원 전용이라 비회원에게는 카드 대신 로그인 안내를 보낸다(OCR·위험분석 설계서 2.2·2.5절).
- 위험분석 보고서 질문은 보고서 조회와 법령 검색을 항상 병렬 실행한다. 법령 원문 문단이 없으면 근거를 지어내지 않고 찾지 못했다고 안내한다.
- 지역추천 뒤 공고 요청이 함께 있으면 `RECOMMEND_REGIONS → FIND_NOTICES`로 의존 관계를 만든다.

## Task 결과 상태

| 상태 | 의미 |
| --- | --- |
| `PENDING` | 실행 전 |
| `RUNNING` | 실행 중 |
| `SUCCESS` | 정상 또는 `NO_RESULT` 완료 |
| `FAILED` | 실행 실패 |
| `SKIPPED` | 선행 실패 또는 조건 미충족으로 실행하지 않음 |

Tool의 `OK/NO_RESULT/NEED_MORE_INFO`는 도메인 결과 상태이고 Task 실행 상태와 구분한다.

- Tool `OK`, `NO_RESULT`, `NEED_MORE_INFO`는 실행 자체가 정상 종료됐으므로 Task `SUCCESS`로 기록한다.
- 선행 Task가 `FAILED`이면 의존 Task는 `SKIPPED`로 기록한다. 별도 `BLOCKED` 상태는 사용하지 않는다.

## 담당자 확인 필요

- [ ] 혜빈: `RECOMMEND_REGIONS`에서 LLM이 직접 채울 인자 범위
- [ ] 용현: `FIND_NOTICES`·`SEARCH_NOTICE_TEXT`의 인자 구성 (같은 Tool 사용은 D-33)
- [ ] 화영·소민: 보고서와 무관한 일반 법령 질문도 `contract_search_law`가 처리할지
- [ ] 전체: Task 추가·통합 시 평가 데이터셋과 Tool 선택 지표 영향
