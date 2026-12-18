# Agent Runtime 설계 초안

- 작성일: 2026-12-17
- 상태: **초안**
- 담당: 소민
- 관련: REQ-012·013·020~023, NFR-006·007·015~017·028~032, D-34~37

> 본문의 단정형 문장은 제안 기준이며, 문서 상태가 `확정`이 되기 전까지는 구현 계약이 아니다.

## 1. 목적

한 턴에서 자연어를 해석하고, 검증된 Tool을 실행하고, 카드와 설명을 생성하는 책임을 정의한다. 이 문서는 Agent 내부 목표 구조이며 API·SSE 최종 형식은 `jipge-docs` 인터페이스 명세와 담당자 합의에 따른다.

## 2. 원칙

- Agent는 Plan-and-Execute 구조를 사용한다.
- LLM은 Task·인자·조건 변경분을 제안하고, 적용·검증·Tool 실행은 코드가 담당한다.
- Domain Tool은 규칙·조회·RAG를 수행하고 사용자 답변 문장을 만들지 않는다.
- P1 지역추천은 규칙 기반과 LLM 재정렬을 비교 평가한 뒤 채택 방식을 정한다.
- 사용자 ID와 권한은 인증된 server context에서만 받는다.
- Card DTO는 ToolResult에서 코드로 일관되게 생성한다.
- LLM에는 설명에 필요한 최소 요약만 전달한다.
- 답변의 수치·판정은 Tool 결과에 존재해야 한다.

## 3. 한 턴의 처리 단계

```text
1. 턴 접수 및 인증 컨텍스트 수신
2. 현재 profile·state·recent messages 로드
3. 입력 유형 분기(message/action/onboarding)
4. 의도·조건 변경분·Task 계획 생성
5. 변경분 타입·범위·권한 검증
6. Task별 필수 state 확인
7. Tool Adapter가 Tool 입력 조립
8. 의존 관계에 따라 Tool 실행
9. ToolResult 생성 및 저장 대상 결과만 완료 payload에 포함
10. Card DTO와 LLM Summary 생성
11. 카드 이벤트 발행 후 설명 스트리밍
12. 수치·판정 일치 검증
13. 완료 또는 실패 보고
```

## 4. 실행 모델

| 항목 | 초안 |
| --- | --- |
| 계획 | 단일 의도는 고정 매핑, 복합 요청은 LLM 구조화 출력 |
| 다시 계획 | 부족 정보 보완 후 최대 1회 |
| 병렬 실행 | 의존하지 않는 Task만 병렬 |
| 의존 실패 | 후속 Task는 `SKIPPED` 처리 |
| 외부 API | 10초 타임아웃, 일시 오류만 최대 1회 재시도 |
| 턴 상한 | 120초 |
| 결과 없음 | 실패가 아닌 `NO_RESULT` |
| 부분 실패 | 완료 결과 유지, 실패 작업만 안내 |

## 5. 상태 책임

| 데이터 | 소유 주체 | Runtime 처리 |
| --- | --- | --- |
| 프로필 | Spring 연계 가정 | 초기 조건으로 사용, 사용자 동의 없이 변경하지 않음 |
| 대화 state | Spring 연계 가정 | 받은 버전에 변경분 적용 후 완료 보고 |
| What-if | 현재 실행 | 세션·프로필에 반영하지 않음 |
| Tool 실행 결과 | Runtime | ToolResult와 메타데이터 연결 |
| SSE 임시 이벤트 | Valkey Streams (D-09, 소민 주담당) | 재연결을 위해 제한 시간 보관 |

`state_version`이 최신이 아니면 자동 덮어쓰지 않는다. 최신 상태를 다시 받은 뒤 새 요청으로 처리한다.

위 표의 Spring 항목(프로필·대화 state)은 현재 사용 가능한 API를 단정하지 않는 목표 연계 구조다. 현식 확인 전에는 신규 백엔드 API나 저장 구조를 요구하지 않는다. Valkey Streams의 보관 기간과 재연결 정책은 D-09에 따라 소민이 정하고 현식(부담당)과 확인한다.

## 6. 대표 실행

### 지역추천 → 공고

```text
RECOMMEND_REGIONS
  → housing_recommend_regions
  → 추천 결과의 sigungu_code 중복 제거
  → FIND_NOTICES
  → policy_search_notices
```

지역추천이 `NO_RESULT`이면 자동으로 서울 전체 공고를 조회하지 않고 완화 제안을 표시한다.

### 정책 부분 판정

```text
JUDGE_ELIGIBILITY
  → policy_judge_eligibility
  → NEED_MORE_INFO + missing_fields
  → 입력 카드
  → 보완 후 같은 Task 재실행
```

### 위험분석 보고서 질문

```text
ASK_RISK_REPORT
  ├─ contract_get_report (항상)
  └─ contract_search_law (항상, 병렬)
     → Agent가 보고서와 법령 근거로 답변 작성
```

정책정의서 v2.1의 "보고서 질문은 법령 근거와 함께 답한다"에 따라 법령 검색을 항상 실행한다. 관련 원문 문단이 없으면(`NO_RESULT`) 법령 근거를 지어내지 않고 보고서 근거만으로 답하며, 법령 근거를 찾지 못했다고 안내한다.

## 7. 오류 흐름

- Task 인자·Adapter 검증 실패: `ToolError(kind=INPUT)`, Tool 미호출
- 인증·소유권 실패: `AUTH` 또는 존재 노출 방지를 위한 `NOT_FOUND`
- 일시 오류: 같은 버전 snapshot으로 최대 1회 재시도
- 전체 실패: `turn.failed`
- 일부 실패: 완료 카드·결과를 유지하고 `turn.completed`에 실패 작업 안내 포함

## 8. 담당자 확인 필요

- [ ] 현식: 턴 접수·완료·실패 API와 state 전달 형식
- [ ] 용현: 결과 카드를 답변보다 먼저 보여 주는 흐름과 입력 카드 제출 흐름
- [ ] 혜빈·용현·화영: Task 의존 관계와 부분 실패 허용 범위
- [ ] 소민: 다시 계획 횟수, Task 상태, 실행 시간 예산
