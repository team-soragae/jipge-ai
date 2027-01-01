# Tool 입출력 공통 계약 v0.1

- 작성일: 2026-12-16
- 상태: **초안**
- 적용 대상: `jipge-ai`의 지역추천·지원정책·위험분석 Tool
- 목적: 담당자별 Tool 명세의 구조, 타입, 단위, 상태, 오류, 개인정보 처리 방식을 통일한다.
- 기준 문서:
  - `jipge-docs/requirements/집게-요구사항-정의서-v2.1.md`
  - `jipge-docs/requirements/집게-정책정의서-v2.1.md`
  - `docs/architecture/agent-runtime.md`
  - `docs/architecture/result-flow.md`
- 관련 요구사항: D-23·33·34, REQ-014·031·035·038·046, NFR-012·014·017·031

> 본문의 "~한다", "금지한다" 같은 문장은 팀 검토를 위한 제안 기준이며, 문서 상태가 `확정`이 되기 전까지는 구현 계약이 아니다.
>
> 이 문서는 AI 모듈 내부의 기술 계약을 정의한다. 정책 대상, 판정 기준, 추천 가중치, 위험 판정 규칙은 각 도메인 명세에서 정의하고 관련 REQ·NFR·D 번호를 연결한다.

## 1. 계약 계층과 책임

자연어 요청부터 화면 카드까지 다음 계층을 분리한다.

```text
사용자 요청
  → Agent Task                 LLM이 선택하는 사용자 작업
  → Task 인자                LLM이 생성하는 최소 인자
  → Tool Adapter               state·profile·server context 조립 및 검증
  → Tool 입력                도메인 함수의 실제 입력
  → ToolResult[T]              Domain Tool의 기준 실행 결과
      ├─ Card DTO              화면 표시용 allowlist
      └─ LLM Summary           설명 생성용 최소 정보
```

### 1.1 Agent Task

- 사용자가 원하는 작업 하나를 뜻한다.
- LLM은 등록된 Task와 Task 인자만 제안한다. Runtime이 Task를 allowlist Tool 실행 계획으로 매핑하며 LLM은 Tool을 직접 선택·호출하지 않는다.
- Task 이름은 `UPPER_SNAKE_CASE`를 사용한다.
- 한 Domain Tool을 여러 Task가 공유할 수 있다.
- Task 이름과 Tool 함수명은 같을 필요가 없다.

예:

```text
JUDGE_ELIGIBILITY       → policy_judge_eligibility
SIMULATE_ELIGIBILITY    → policy_judge_eligibility
FIND_NOTICES            → policy_search_notices
SEARCH_NOTICE_TEXT      → policy_search_notices
```

### 1.2 Task 인자

- LLM이 생성해야 하는 값만 포함한다.
- `user_id`, 권한, 프로필 전체, 세션 전체, 내부 결과 원문을 포함하지 않는다.
- 서버나 기존 상태에서 얻을 수 있는 값은 Adapter가 주입한다.
- Pydantic 모델로 타입, 필수 여부, enum, 범위를 검증한다.

### 1.3 Tool Adapter

- Task 인자와 서버 상태를 Tool 입력으로 변환한다.
- 사용자 식별자와 권한 확인 결과는 server context에서만 받는다.
- 공통 state 경로와 도메인 필드 사이의 매핑을 담당한다.
- 단위 변환은 Adapter 경계에서만 수행한다.
- Runtime이 고정한 버전 snapshot을 고정된 `execution_context`로 Tool 입력에 주입한다. 이는 LLM 인자나 trace 메타데이터가 아니다.
- 필수 state가 없으면 Tool을 호출하지 않고 부족 정보 응답을 만든다.
- `ToolResult[T]`에서 Card DTO와 LLM Summary를 코드로 일관되게 생성한다.

### 1.4 Domain Tool

- 규칙 계산, DB 조회, 외부 데이터 조회 또는 RAG 검색을 수행한다.
- 시그니처는 `async def fn(req: InputModel) -> OutputModel`을 사용한다.
- 사용자 권한이나 사용자 사실을 추측하지 않는다.
- 입력에 없는 수치·판정을 생성하지 않는다.
- P0 Tool은 읽기 전용이며 같은 입력과 버전의 재호출에 안전해야 한다.
- 자유 문장보다 enum, reason code, 수치, 근거를 반환한다.

## 2. 이름, 타입, 단위 규칙

### 2.1 이름 규칙

| 대상 | 규칙 | 예 |
| --- | --- | --- |
| Agent Task | `UPPER_SNAKE_CASE` | `RECOMMEND_REGIONS` |
| Tool 함수 | `<domain>_<verb>_<object>`, `snake_case` | `policy_judge_eligibility` |
| Tool 입력·출력 JSON/Pydantic 필드 | `snake_case` | `monthly_rent_krw` |
| 레포 간 JSON(대화 `state` 경로, SSE 카드, 내부 API) | `camelCase`. Python 모델은 alias로 변환 | `conditions.budget.monthlyRentMaxKrw`, `fallbackText` |
| 카드 type | `PascalCase` + `Card` (Agent 인터페이스 명세 6.2절) | `PolicyResultCard` |
| enum 값 | `UPPER_SNAKE_CASE` | `NEED_MORE_INFO` |
| 오류·reason code | `UPPER_SNAKE_CASE` | `ADDRESS_NOT_FOUND` |
| ID | `<resource>_id` | `policy_id`, `result_id` |
| 행정 코드 | `<resource>_code` | `sigungu_code`, `bjd_code` |
| 날짜 | `<meaning>_date` | `apply_start_date` |
| 시각 | `<meaning>_at` | `created_at` |
| 금액 | `_krw` | `monthly_rent_krw` |
| 백분율·비율 | `_percent`, `_ratio` | `base_rate_percent` |

다음은 금지한다.

- 같은 의미에 `gu`, `district`, `region`을 혼용한다.
- ID와 표시명을 한 필드에 넣는다.
- `type`, `status`, `result`처럼 범위가 넓은 이름을 문맥 없이 사용한다.
- enum 값을 검증 없는 자유 문자열로 받는다.
- 단위를 필드 설명에만 숨긴다.

### 2.2 기본 타입과 단위

| 의미 | 타입 | 규칙 | 예 |
| --- | --- | --- | --- |
| 금액 | `int` | 원 단위, 0 이상, `float` 금지 | `550000` |
| 개수 | `int` | 0 이상 | `5` |
| 시간(분) | `int` | 정수 분 | `40` |
| 백분율 | `Decimal` 또는 JSON `number` | 값 자체가 %, 3.62%는 `3.62` | `3.62` |
| 비율 | `Decimal` 또는 JSON `number` | 0~1 | `0.82` |
| 점수 | `int` | 기본 0~100, 다른 범위는 명시 | `82` |
| 날짜 | `date` / JSON `string` | `YYYY-MM-DD` | `2026-12-16` |
| 연월 | `string` | `YYYY-MM` | `2026-12` |
| 시각 | timezone-aware `datetime` | ISO 8601, 저장은 UTC | `2026-12-16T03:00:00Z` |
| 코드 | `string` | 앞자리 0 보존 | `"11440"` |
| ID | `string` | 형식을 해석하지 않는 문자열 | `"result_01..."` |
| URL | `HttpUrl` | HTTPS 원칙 | `https://...` |

금액과 비율 규칙:

- 공통 계약과 Agent 내부 금액은 원 단위 정수로 통일한다.
- 도메인 구현이 만 원 단위를 쓰면 Adapter에서 원 단위로 변환한다.
- 화면 표시 단위를 바꿔도 원본 값과 변환은 같은 입력이면 항상 같은 결과여야 한다.
- 반올림이 필요하면 도메인 명세에 위치와 방식을 적는다. JSON 직렬화 전에 `Decimal`로 계산하고 합의한 자릿수로 반올림한다.
- JSON에서는 `Decimal`을 number로 내보내며, 계약 테스트는 직렬화된 값과 허용 정밀도를 검증한다.
- `_percent`의 `3.62`는 3.62%, `_ratio`의 `0.0362`는 3.62%다.
- 금리 차이는 `%p`임을 필드명이나 설명에 명시한다.

날짜와 지역 코드 규칙:

- 판정 기준일은 `basis.evaluation_date`에 기록한다.
- 사용자 지역 기준 날짜는 `Asia/Seoul`을 사용한다.
- timezone 없는 datetime은 금지한다.
- `bjd_code`는 법정동코드 10자리 문자열이다.
- `sigungu_code`는 시군구 코드 5자리 문자열이다.
- 모듈 간 조회와 조인은 코드를 사용하고 이름은 표시용으로만 쓴다.

## 3. 필수값, `null`, 빈 값, 기본값

| 값 | 의미 |
| --- | --- |
| `null` | 값이 없음을 뜻한다. 논리에 영향을 주면 별도 reason/status로 `UNKNOWN`, `NOT_PROVIDED`, `NOT_APPLICABLE`을 구분한다. |
| `0` | 값이 0이라고 확인됨 |
| `false` | 거짓이라고 확인됨 |
| `[]` | 조회·계산 결과가 없다고 확인됨 |
| `{}` | 유효한 빈 객체가 도메인상 의미가 있을 때만 사용 |
| 필드 생략 | 계약상 선택 필드이며 응답에 포함하지 않기로 한 경우 |

공통 원칙:

- 모르는 값을 `0`, `false`, `[]`, `""`로 대신하지 않는다.
- `Optional` 필드는 `null`이 가능한 이유와 구분용 reason/status 필드를 설명한다.
- 정책 판단에 영향을 주는 기본값은 암묵적으로 넣지 않고 `assumptions`에 기록한다.
- 배열은 같은 타입만 가지며 정렬 기준과 중복 허용 여부를 명시한다.
- 정상적인 결과 없음은 `status: NO_RESULT`로 표현한다. 컬렉션 결과는 빈 배열, 단일 객체 결과는 `null`, 복합 결과는 도메인 명세에 정의한 빈 구조를 사용한다.

## 4. 공통 enum

### 4.1 `ToolResultStatus`

| 값 | 의미 | 예외 여부 | Agent 처리 |
| --- | --- | --- | --- |
| `OK` | 정상 완료 | 아니요 | 카드·설명 생성 |
| `NO_RESULT` | 정상 처리했지만 결과 없음 | 아니요 | 빈 상태·조건 완화 안내 |
| `NEED_MORE_INFO` | 추가 정보가 필요함. 부분 결과가 있을 수 있음 | 아니요 | 가능한 결과와 입력 요청 표시 |

- `NO_RESULT`와 `NEED_MORE_INFO`는 예외를 발생시키지 않는다.
- 입력 모델 자체가 유효하지 않으면 `NEED_MORE_INFO`가 아니라 입력 오류다.
- 도메인 상태는 공통 `status`와 별도 필드로 둔다.
- Adapter가 Tool을 호출하지 않고 `NEED_MORE_INFO`를 만들면 `data`는 `null`이다.

### 4.2 도메인 공통 권장 enum

| 용도 | 값 |
| --- | --- |
| 정책 판정 | `ELIGIBLE`, `INELIGIBLE`, `NEED_MORE_INFO`, `NOT_SUPPORTED` |
| 조건별 판정 | `PASS`, `FAIL`, `UNKNOWN` |
| 위험분석 전체 등급 | `NO_SIGNAL`, `CHECK_NEEDED`, `SIGNAL` (테이블 정의서 `risk_analyses.overall_level`) |
| 위험분석 항목 결과 | 전체 등급 3개 + `UNKNOWN`. `UNKNOWN`은 전체 등급 계산에서 빼고 개수는 항상 표시(OCR·위험분석 설계서 7.3절) |
| 공고 상태 | `UPCOMING`, `OPEN`, `CLOSED`, `ALWAYS_OPEN` |
| 경고 심각도 | `INFO`, `WARNING` |

- 내부 enum과 화면 문구를 분리한다.
- `UNKNOWN`을 `false`나 “위험 없음”으로 바꾸지 않는다.
- 도메인 enum은 명세에 집계 규칙과 Agent 처리 방식을 함께 적는다.

### 4.3 `InputSource`

```text
LLM_ARGUMENT
SESSION_STATE
PROFILE
SERVER_CONTEXT
PREVIOUS_RESULT
DEFAULT
ADAPTER_DERIVED
```

입력 명세의 각 필드는 출처를 하나 이상 가진다. 판정에 영향을 주는 `DEFAULT`는 `assumptions`에도 기록한다.

## 5. 공통 입력 계약

모든 Tool 입력 명세는 다음 열을 사용한다.

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |

모든 Tool 입력에는 Adapter가 주입하는 다음 고정 실행 컨텍스트를 포함한다.

| 필드 | 타입 | 필수 | nullable | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `execution_context.evaluation_date` | `date` | 예 | 아니요 | `SERVER_CONTEXT` | 이번 실행의 판정 기준일 |
| `execution_context.rule_version` | `string` | 조건부 | 예 | `SERVER_CONTEXT` | 규칙을 쓰지 않는 Tool은 `null`. 규칙을 쓰는 Tool에 `null`이 오면 Tool이 최신 버전을 쓴다(6.3절) |
| `execution_context.data_version` | `string` | 조건부 | 예 | `SERVER_CONTEXT` | 버전 데이터가 없는 Tool만 `null` |

`execution_context`는 Tool 입력의 일부지만 Task 인자에는 노출하지 않는다. Domain Tool은 이 snapshot을 사용하고 결과에 실제 사용한 버전을 그대로 반환한다.

### 5.1 사용자 식별자와 권한

- Task 인자에 `user_id`를 넣지 않는다.
- 회원 전용 Tool의 사용자 식별자는 인증된 server context가 제공한다.
- `result_id` 같은 리소스 ID만으로 소유권을 신뢰하지 않는다.
- 비회원에게는 회원 전용 Task를 제공하지 않는 것을 우선한다.
- 권한 검증 구현은 현재 인증 구조를 따르며 이 문서에서 백엔드 상태값을 새로 정의하지 않는다.

### 5.2 부족 정보와 가정값

- Adapter가 수행에 필요한 공통 state 값을 Tool 호출 전에 확인한다.
- 필수 state가 없고 Tool을 호출할 수 없으면 Adapter가 `status=NEED_MORE_INFO`인 `ToolResult`를 만든다. `basis.evaluation_date`는 요청 시점의 서비스 기준일을 쓰고 버전은 선택 전이면 `null`로 둔다.
- 부분 판정이 가능한 도메인만 `missing_fields`를 정상 결과로 반환한다.
- `missing_fields.path`는 공통 state 경로를 사용한다.
- 사용자 사실을 임의로 가정하지 않는다.
- What-if 값은 실제 조건과 분리하고 세션·프로필을 변경하지 않는다.

```json
{
  "path": "conditions.income.householdMonthlyKrw",
  "reason_code": "POLICY_INCOME_UNKNOWN",
  "required_by": ["MOLIT_YOUTH_MONTHLY_RENT"]
}
```

### 5.3 공통 state 경로

공통 경로는 점 표기법을 사용한다. 아래 최상위 구분만 공통으로 예약한다.

| 구분 | 의미 | 예 |
| --- | --- | --- |
| `conditions.*` | 현재 대화의 실제 탐색·판정 조건 | `conditions.budget.monthlyRentMaxKrw` |
| `whatIf.*` | 현재 요청에만 적용하는 가정 조건 | `whatIf.income.householdMonthlyKrw` |
| `profile.*` | 사용자가 저장에 동의한 프로필 값 | `profile.residence.sigunguCode` |
| `context.*` | 인증·요청 등 서버 제공 컨텍스트 | `context.authenticated` |
| `results.*` | 이전 Tool 결과 참조 | `results.policy.resultId` |

- 경로는 camelCase로 쓴다. `state`가 API로 그대로 나가므로 API 명세의 필드 규칙을 따른다(jipge-docs 상태 설계서 v1.0 3.2절). Python 모델은 snake_case 필드에 alias를 둔다. Tool 입력·출력 필드(`execution_context`, `reason_code` 등)는 내부 모델이라 snake_case를 유지한다.
- 각 도메인 명세는 사용하는 전체 경로, 타입, nullable 여부를 입력 표에 적는다. 같은 경로의 최초 승인 정의가 공통 정의가 된다.
- 새 명세를 검토할 때 `docs/tools/` 전체에서 같은 경로를 검색한다. 타입·단위·nullable 의미가 다르면 승인 전에 공통 경로를 수정하거나 도메인 전용 경로로 분리한다.
- 새 최상위 구분은 공통 계약 변경으로 검토한다.
- 경로 이름 변경은 기존 코드가 깨지는 변경이다. 이전 경로 지원 기간과 변환 규칙을 함께 적는다.

## 6. 공통 출력 계약

모든 `ToolResult[T]`는 다음 응답 형식을 따른다.

```json
{
  "status": "OK",
  "data": {},
  "missing_fields": [],
  "warnings": [],
  "assumptions": [],
  "basis": {
    "evaluation_date": "2026-12-16",
    "sources": [],
    "calculation_codes": []
  },
  "rule_version": null,
  "data_version": null
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `status` | `ToolResultStatus` | 예 | 공통 처리 상태 |
| `data` | 도메인 모델 또는 `null` | 예 | 도메인 결과 |
| `missing_fields` | `list[MissingField]` | 예 | 없으면 `[]` |
| `warnings` | `list[ToolWarning]` | 예 | 없으면 `[]` |
| `assumptions` | `list[Assumption]` | 예 | 없으면 `[]` |
| `basis` | `ResultBasis` | 예 | 기준일·출처·산식 코드 |
| `rule_version` | `string|null` | 예 | 규칙을 사용하지 않으면 `null` |
| `data_version` | `string|null` | 예 | 버전 데이터가 없으면 `null` |

`basis.sources`에는 가능한 경우 `source_id`, 제목, URL, 기준일, 페이지·조항·청크 ID를 기록한다. 저장 데이터로 대체하면 실제 기준일과 warning을 포함한다.

### 6.1 공통 모델 최소 스키마

| 모델 | 필드 | 규칙 |
| --- | --- | --- |
| `MissingField` | `path: str`, `reason_code: str`, `required_by: list[str] = []` | `path`는 5.3절의 공통 state 경로 |
| `ToolWarning` | `code: str`, `severity: WarningSeverity`, `message_key: str`, `safe_message: str` | 모두 필수 |
| `Assumption` | `path: str`, `value: JSON value`, `reason_code: str` | 모두 필수, 사용자 사실을 가정하지 않음 |
| `SourceRef` | `source_id: str|null = null`, `title: str`, `url: HttpUrl|null = null`, `as_of_date: date|null = null`, `page: int|null = null`, `article: str|null = null`, `chunk_id: str|null = null` | `title`만 필수, `page`는 1 이상 |
| `ResultBasis` | `evaluation_date: date`, `sources: list[SourceRef] = []`, `calculation_codes: list[str] = []` | `evaluation_date` 필수 |
| `ToolError` | `kind: ToolErrorKind`, `code: str`, `message_key: str`, `safe_message: str`, `field: str|null = null`, `retryable: bool = false`, `details: object|null = null` | 앞의 네 필드 필수, 8절 적용 |

`JSON value`는 `null`, bool, number, string, 배열, 객체 중 하나다. 실제 공통 Pydantic 모델은 이 스키마를 그대로 구현하고 임의 필드 추가를 금지한다.

### 6.2 Runtime 소유 메타데이터

다음 값은 Domain Tool이 아니라 Agent Runtime 또는 저장 계층이 생성한다.

```json
{
  "result_id": "res_01JEXAMPLE",
  "request_id": "request_123",
  "turn_id": "turn_123",
  "tool_name": "policy_judge_eligibility",
  "state_version": 7,
  "attempt": 1,
  "started_at": "2026-12-16T03:00:00Z",
  "completed_at": "2026-12-16T03:00:01Z"
}
```

- `result_id`, `request_id`, 시각, 시도 횟수 같은 trace 메타데이터를 Tool 입력 모델에 섞지 않는다. 5절의 버전 `execution_context`는 예외로 Tool 입력에 포함한다.
- trace와 결과 저장에서 `ToolResult`에 연결한다.
- What-if 결과는 필요할 때 `base_result_id`를 추가한다.
- 위 `result_id`는 **현재 실행 결과를 실제로 저장할 때만** 생성한다. 비저장 조회·근거 Tool 실행에는 새 `result_id`가 없으며 `request_id`·`turn_id`로 실행을 식별한다.
- 비저장 Tool이 기존 결과를 조회할 때 입력으로 받은 ID는 `source_result_id`로 Tool 입력과 data에 둔다. 새 결과 ID와 구분한다.

### 6.3 버전 선택과 재현

- Runtime은 Tool 호출 시작 시 사용할 `rule_version`과 `data_version` snapshot을 고정하고 Adapter가 `execution_context`에 주입한다.
- Domain Tool은 실제 사용한 버전을 결과에 반환한다. 규칙이나 버전 데이터가 없는 Tool만 `null`을 사용한다.
- 규칙이 코드와 함께 배포되는 Tool(예: `policy_judge_eligibility`)은 `rule_version`이 `null`이면 Tool이 최신 버전을 고르고, 실제 사용한 버전을 결과 `rule_version`에 반환한다. 같은 배포에서는 최신 버전이 같고, 결과에 버전이 남아 재현할 수 있다. Agent가 registry 밖에서 도메인의 버전 목록을 조회하지 않게 하기 위함이다(AGENTS.md 3절, jipge-ai #117 리뷰).
- 이미 저장된(수정 불가) 결과를 조회하는 Tool은 예외다. Runtime이 버전을 미리 알 수 없으므로 `execution_context`의 버전을 `null`로 주입하고, Tool이 저장된 결과의 생성 당시 버전을 반환한다.
- 재시도는 최초 호출과 같은 snapshot을 사용한다. 최신 데이터로 다시 실행하면 새 요청·새 결과로 취급한다.
- 같은 정규화 입력과 같은 버전 snapshot은 동일한 판정·수치를 만들어야 한다. 외부 비결정 요소가 있으면 명세와 `basis`에 기록한다.

## 7. Card DTO, LLM Summary, 결과 저장

### 7.1 Card DTO

- 등록된 `type`과 `schema_version`을 가진다.
- `ToolResult`의 allowlist 필드만 사용한다.
- 수치·판정·reason code를 바꾸지 않는다.
- 내부 점수, 검색 score, 개인정보, 디버그 정보는 제거할 수 있다.
- 포맷과 단위 변환은 같은 입력이면 항상 같은 결과여야 한다.
- 카드 registry는 `type + schema_version`을 고유 키로 사용한다. `schema_version`은 현재 저장 계약에 맞춘 정수이며, 호환되지 않는 필드 삭제·타입·의미 변경 시 1씩 올린다. 호환 필드 추가는 같은 버전에서 허용하되 기존 화면 코드가 무시할 수 있어야 한다.
- 알 수 없는 카드 type/version은 임의 렌더링하지 않고 `fallbackText`를 기본 카드로 보여 준다.
- 카드 type은 jipge-docs Agent 인터페이스 명세 v1.0 6.2절의 10개 이름만 쓴다(예: `RegionRecommendationCard`, `PolicyResultCard`).
- `fallbackText`는 Card Adapter가 Tool별 템플릿으로 만드는 한두 문장 요약이다(500자 이내, LLM 미사용). React의 접근성 라벨·기본 카드, Spring의 `ui_components.fallback_text`, 다음 턴 `recentMessages`의 카드 요약에 쓴다. 개인정보와 소득·자산 원값은 넣지 않는다.
- SSE와 저장 형식은 camelCase다. `componentId`와 `supersedes`는 Runtime이 붙인다.

```json
{
  "type": "PolicyResultCard",
  "schemaVersion": 1,
  "resultId": "res_01JEXAMPLE",
  "props": {},
  "fallbackText": "서울시 청년월세 지원: 추가 확인 필요(소득 정보 없음)"
}
```

### 7.2 LLM Summary

- 답변 작성에 필요한 최소 정보만 포함한다.
- 원본에 없는 수치·판정을 추가하지 않는다.
- 소득·자산 원값은 제외하고 판정 결과나 필요한 구간만 제공한다.
- 개인정보는 필요하지 않으면 제외하고, 대상 구분이나 설명에 필요할 때만 마스킹한 표시값을 사용한다.
- 검색 score, trace용 내부 ID, 디버그 필드는 제외한다. 후속 선택에 필요한 `result_id` 같은 리소스 ID는 자연어 본문이 아니라 선택 버튼 데이터로 전달할 수 있다.
- Tool의 reason code와 근거를 우선 전달한다.

```text
ToolResult[T] = Domain Tool의 기준 실행 결과
Card DTO      = 화면 표시용 변환 결과
LLM Summary   = 답변 생성용 최소 요약
```

### 7.3 저장 범위

`ToolResult[T]`는 모든 Domain Tool 실행이 따르는 공통 반환 모델이다. 이 중 사용자에게 카드·이력으로 남기는 **저장 대상 ToolResult**만 회원은 `analysis_results`, 비회원은 Valkey에 보관한다. 저장 대상 결과의 `result_id`는 FastAPI가 `res_` 형식으로 생성하고, 카드는 저장된 ToolResult에서 코드로 일관되게 생성한다(D-34). 조회·근거 조립용 ToolResult와 Tool 호출 전 `NEED_MORE_INFO`는 신규 `analysis_results`로 저장하지 않는다.

| Domain Tool | 저장 시 `analysis_results.tool` | 저장 여부 |
| --- | --- | --- |
| `housing_recommend_regions` | `recommend_regions` | 저장 대상 |
| `policy_judge_eligibility` | `judge_eligibility` | 저장 대상 |
| `policy_search_notices` | `search_notices` | 사용자에게 결과로 남길 때 저장 |
| 탭 실행 주거비 비교 | `compare_housing_cost` | 탭 실행(`runs/complete`)에서 저장 |
| 위험분석 실행 결과 | `analyze_risk` | 버튼/API 실행 흐름에서 저장 |
| `contract_get_report` | - | 기존 `analyze_risk` 결과 조회이므로 신규 저장하지 않음 |
| `contract_search_law` | - | 답변 근거용 일시 결과이므로 신규 저장하지 않음 |
| `contract_list_reports` | - | 기존 이력 조회이므로 신규 저장하지 않음 |

`compare_housing_cost`는 API 명세 v2.0의 탭 실행(`POST /ai/v1/tools/{tool}/runs`) Tool 목록에 있다. 채팅에서는 D-33에 따라 주거비 비교가 `judge_eligibility` 결과에 포함되고, 탭에서는 `compare_housing_cost`로 따로 실행해 `analysis_results.tool = compare_housing_cost`로 저장한다. 탭의 `compare_housing_cost`는 별도 Tool 명세 없이 `policy_judge_eligibility`의 주거비 계산 로직을 재사용하는 탭 진입점이다. `HousingCostCompareCard`는 탭에서만 쓰고 채팅에서는 보내지 않는다(용현 리뷰).

저장 대상 결과는 테이블의 NOT NULL 계약에 맞게 `rule_version`과 `data_version`을 반드시 문자열로 채운다. 해당 개념을 사용하지 않으면 `NOT_APPLICABLE`을 기록한다. 저장하지 않는 일시 결과는 공통 응답 형식에서 `null`을 사용할 수 있다. 이 문서는 새 Tool enum이나 테이블 변경을 요구하지 않는다.

### 7.4 저장 컬럼 매핑

`analysis_results.schema_version`과 Card DTO의 `schema_version`은 별개다.

| 버전 | 의미 | 생성 주체 |
| --- | --- | --- |
| `analysis_results.schema_version` | 저장된 `input`·`output` 응답 형식 버전 | Runtime의 결과 저장 Adapter |
| `ui_components.schema_version` | 카드 `props` 형식 버전 | Card Adapter |

둘 다 현재 DB 계약에 맞춘 정수이며 최초 버전은 `1`이다. 저장 결과 형식과 카드 형식은 독립적으로 변경될 수 있으므로 값이 항상 같다고 가정하지 않는다.

저장 Adapter는 다음과 같이 매핑한다.

| `analysis_results` 컬럼 | 값 |
| --- | --- |
| `tool` | 위 저장 범위 표의 Tool 이름 매핑 |
| `schema_version` | 저장 결과 응답 형식 버전 `1` |
| `input` | 정규화된 계산 입력. `auth_context`, 사용자 ID, 요청 토큰은 제외하고 소득·자산은 원값 대신 판정에 사용한 구간만 저장 |
| `output` | `ToolResult` 응답 형식. 원본 파일·비밀정보·저장 금지 개인정보는 포함하지 않음 |
| `state_version`, `profile_version` | 실제 계산에 사용한 버전, 해당 없으면 DB 계약에 따라 `null` |
| `rule_version`, `data_version` | 결과의 동일 필드. `null`이면 저장 전에 `NOT_APPLICABLE`로 정규화 |
| `member_id` | 인증된 server context의 사용자 ID. LLM 인자에서 받지 않음 |
| `source` | 채팅 실행은 `CHAT`, 탭(버튼) 실행은 `TAB` |
| `conversation_id`, `turn_id` | 채팅 실행이면 현재 대화·턴 ID, 탭 실행이면 `null` |
| `is_what_if` | `SIMULATE_ELIGIBILITY`처럼 `whatIf.*` 가정값으로 계산하면 `true`, 실제 조건이면 `false` |

저장 여부는 LLM이 결정하지 않고 Task→Tool 실행 계획에 고정한다.

| 실행 | 저장 조건 |
| --- | --- |
| `housing_recommend_regions` | `OK` 또는 `NO_RESULT`로 사용자 결과를 반환할 때 저장 |
| `policy_judge_eligibility` | `OK`, `NO_RESULT`, `NEED_MORE_INFO` 중 재현할 판정 결과가 있을 때 저장. Tool 호출 전 Adapter가 만든 단순 `NEED_MORE_INFO`는 저장하지 않음 |
| `policy_search_notices(LIST_NOTICES)` | 결과 카드를 만들 때 저장 |
| `policy_search_notices(SEARCH_PASSAGES)` | 답변 근거용이므로 저장하지 않음 |
| `policy_judge_eligibility` (What-if) | 판정 결과와 같은 조건으로 저장하고 `is_what_if=true`, 필요하면 `output`에 `base_result_id` 포함 |
| 오류·예외 | `analysis_results`에 저장하지 않고 turn trace·오류 계약으로 처리 |

## 8. 공통 오류 계약

### 8.1 `ToolErrorKind`

| kind | 의미 | 기본 재시도 | 예 |
| --- | --- | --- | --- |
| `INPUT` | 형식·범위·조합 오류 | 아니요 | `INVALID_INPUT` |
| `AUTH` | 인증 필요 또는 권한 없음 | 아니요 | `AUTHENTICATION_REQUIRED` |
| `NOT_FOUND` | 리소스가 없거나 공개 불가 | 아니요 | `RESOURCE_NOT_FOUND` |
| `CONFLICT` | 상태·버전 충돌 | 최신 상태 조회 후 판단 | `STATE_VERSION_CONFLICT` |
| `TRANSIENT` | 외부 API·네트워크·일시적 시간 초과 | 최대 1회 | `EXTERNAL_API_ERROR` |
| `INTERNAL` | 예상하지 못한 내부 오류 | 아니요 | `INTERNAL_ERROR` |

공통 오류 코드는 다음을 우선 사용한다.

```text
INVALID_INPUT
MISSING_REQUIRED_VALUE
AUTHENTICATION_REQUIRED
FORBIDDEN
RESOURCE_NOT_FOUND
STATE_VERSION_CONFLICT
RESULT_VERSION_CONFLICT
EXTERNAL_API_ERROR
TIMEOUT
INTERNAL_ERROR
```

- 도메인 오류 코드는 `<DOMAIN>_<MEANING>` 형식을 권장한다(예: `HOUSING_ADDRESS_NOT_FOUND`).
- 공통 코드와 의미가 같으면 도메인 코드를 새로 만들지 않는다.

오류 모델:

```json
{
  "kind": "INPUT",
  "code": "HOUSING_ADDRESS_NOT_FOUND",
  "message_key": "tool.housing_address_not_found",
  "safe_message": "직장 위치를 찾지 못했어요. 서울 지하철역이나 동 이름(예: 강남역, 역삼동)으로 알려 주세요.",
  "field": "conditions.work.address",
  "retryable": false,
  "details": null
}
```

오류 처리 규칙:

- Domain Tool은 성공·부분·결과 없음일 때 `ToolResult`를 반환하고, 처리 실패는 `JipgeError` 계열 예외를 발생시킨다.
- Agent Runtime은 예외를 `ToolError`로 매핑해 실패한 `TaskResult`에 저장한다. `ToolError`는 성공 응답 형식의 필드가 아니다.
- Task 인자 또는 Adapter의 Pydantic 검증 실패도 Runtime이 `ToolError(kind=INPUT)`로 매핑해 실패한 `TaskResult`에 저장하며 Domain Tool은 호출하지 않는다.
- Pydantic validation error, stack trace, SQL, 내부 URL, API key, 외부 원문을 노출하지 않는다.
- `details`는 사용자·카드·LLM에 전달하지 않는다. 단, 사용자가 골라야 하는 후보(`details.candidates`)는 되묻는 질문에 보여 줄 수 있다(예: `HOUSING_ADDRESS_AMBIGUOUS`의 `["강남구 신사동", "관악구 신사동", "은평구 신사동"]`).
- `candidates`는 문자열 목록이며 공개된 이름만 넣는다. 사용자 입력 원문, 개인정보, 내부 ID는 넣지 않는다.
- `TRANSIENT`만 10초 타임아웃 후 최대 1회 재시도한다.
- 저장 데이터로 대체했으면 오류 대신 정상 결과와 warning을 반환한다.
- 재시도 후 실패하면 해당 작업만 실패시키고 완료된 독립 작업은 유지한다.
- `CONFLICT`의 최신 상태 조회와 재실행은 자동 재시도가 아니라 새 요청이다. 사용자 의도와 최신 상태를 다시 확인한 뒤 실행한다.
- 현재 `app/core/exceptions.py`와 이름이 다른 코드는 구현 PR에서 매핑·마이그레이션한다. 이 문서만으로 기존 API 오류 응답을 즉시 변경하지 않는다.

## 9. 실행, 재시도, 부작용

| 항목 | 공통 규칙 |
| --- | --- |
| 부작용 | P0 Agent Tool은 읽기 전용 |
| 멱등성 | 같은 입력·같은 버전 재호출에 안전 |
| 외부 API 타임아웃 | 10초 |
| 외부 API 재시도 | `TRANSIENT`에 한해 최대 1회 |
| 저장 데이터 대체 | 가능하면 실제 기준일과 warning을 포함해 정상 반환 |
| Agent 전체 실행 상한 | 120초 |
| 부분 실패 | 독립 작업과 완료 결과 유지 |
| 결과 없음 | 예외가 아닌 `NO_RESULT` |

- Tool 내부에서 사용자 프로필, 세션, 대화, 결과를 직접 저장하지 않는다.
- 상태 변경과 완료 저장은 Runtime과 현재 서버 연계 구조가 담당한다.
- 재시도 횟수와 대체 데이터 사용 여부를 trace에 기록한다.

## 10. 개인정보와 로그

모든 Tool 명세에 다음 위치별 allowlist를 작성한다.

| 위치 | 포함 가능 | 금지·마스킹 |
| --- | --- | --- |
| Tool 입력 | 처리에 필요한 값 | 불필요한 프로필 전체 |
| ToolResult | AI 모듈의 결과 변환·재현에 필요한 결과 | 원본 파일·비밀정보 |
| Card DTO | 사용자에게 보여 줄 정보 | 내부 점수·다른 사용자 정보 |
| LLM Summary | 설명에 필요한 최소 정보 | 원본 이미지·상세 식별정보 |
| trace/log | ID, 상태, 시간, 오류 코드. trace에는 모델, 토큰 수·글자 수, 검색 개수, 최고 유사도, 출처 ID도 | 소득·자산 원값, 전체 주소, 원문 보고서, 질문·답변·검색 문단 원문 |

공통 원칙:

- 업로드 원본 이미지는 LLM에 보내지 않는다.
- 개인정보는 필요하지 않으면 제외한다. 대상 구분이나 설명에 필요할 때만 마스킹한 표시값을 전달한다.
- 위험분석은 질문에 필요한 항목만 LLM에 전달한다.
- 다른 사용자나 다른 세션의 결과를 섞지 않는다.
- 실제 개인정보를 테스트 fixture와 평가 데이터에 사용하지 않는다.
- DB 이력과 백엔드 API·DTO의 상세 규칙은 이 문서가 새로 정의하지 않는다. 관련 상위 문서와 담당자 합의를 따른다.

## 11. 구현 정합성 및 적용 순서

이 문서는 목표 계약이다. 현재 골격 코드에는 다음 차이가 있다.

| 현재 코드 | 목표 계약 | 적용 방식 |
| --- | --- | --- |
| Tool 입력 Pydantic 모델이 곧 LLM 인자 스키마 | Task 인자와 Tool 입력 분리 | Adapter 설계 시 단계적으로 분리 |
| `TaskStatus`: 소문자 `success/failed/skipped` | Tool 결과 enum: 대문자 `OK/NO_RESULT/NEED_MORE_INFO` | 실행 상태와 도메인 결과 상태를 별도 모델로 유지 |
| `JipgeError` 예외 계층 | `ToolErrorKind` 6종 | 예외와 Agent용 오류 모델 사이 매핑 추가 |
| 카드가 Tool 결과를 그대로 사용한다는 기존 주석 | `ToolResult`에서 Card DTO를 코드로 일관되게 생성 | `docs/architecture/result-flow.md`와 v2.1 기준으로 후속 구현 |

적용 순서:

1. 담당자가 12절 템플릿으로 Tool별 명세를 작성한다.
2. Task 인자와 Tool 입력을 분리한다.
3. `ToolResult`와 reason code를 먼저 확정한다.
4. 소민이 Card DTO와 LLM Summary 매핑을 작성한다.
5. 담당자가 수치·판정·근거의 일치를 검수한다.
6. 공통 모델과 Adapter를 구현하고 계약 테스트를 추가한다.
7. 팀 승인 후 이 문서 상태를 `확정`으로 변경한다.

## 12. 담당자용 Tool 명세 템플릿

아래 12절을 복사해 Tool별 Markdown 파일을 작성한다.

````markdown
# `<tool_name>` Tool 입출력 명세

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | |
| 상태 | 초안 / 검토 중 / 확정 |
| 관련 Agent Task | |
| 관련 REQ·NFR·D | |
| 회원 전용 | 예 / 아니요 |
| 읽기 전용 | 예 / 아니요 |
| 함수 | `async def ...` |

### 하는 일

-

### 하지 않는 일

-

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | |
| 필수 state 경로 | |
| 권한 검증 위치 | |
| 사용자 ID 주입 주체 | |
| 의존 결과 | |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 설명 |
| --- | --- | --- | --- | --- | --- | --- |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |

## 5. 처리 규칙과 버전

1.
2.
3.

- `rule_version`:
- `data_version`:
- 기준일:

## 6. ToolResult 출력

공통 응답 형식은 공통 계약 6절을 따른다.

| `data` 필드 | 타입 | 필수 | nullable | 단위·enum | 설명 |
| --- | --- | --- | --- | --- | --- |

| 도메인 상태 | 의미 | 집계 규칙 | Agent 처리 |
| --- | --- | --- | --- |

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| 카드 type | (Agent 인터페이스 명세 6.2절 이름) |
| schema version | |
| fallbackText | (요약 템플릿, 500자 이내) |
| 제외 필드 | |
| 마스킹 필드 | |

| ToolResult 경로 | Card DTO 경로 | 변환 |
| --- | --- | --- |

## 8. LLM Summary

| 전달 필드 | 전달 이유 | 변환·마스킹 |
| --- | --- | --- |

### 전달하지 않는 필드

-

## 9. 부족 정보와 reason code

| state 경로 | 필요한 조건 | reason code | required_by |
| --- | --- | --- | --- |

| reason code | 의미 | 근거 필드 | 카드 문구 키 |
| --- | --- | --- | --- |

## 10. 오류와 실행 정책

| kind | code | field | retryable | 발생 조건 | Agent 처리 |
| --- | --- | --- | --- | --- | --- |

| 실행 항목 | 값 |
| --- | --- |
| Tool 타임아웃 | |
| 외부 API 타임아웃 | 10초 |
| 재시도 | `TRANSIENT`만 최대 1회 |
| 캐시 | |
| 저장 데이터 대체 | |
| 멱등성 키 | 해당 없음 / 값 |

## 11. 개인정보와 로그

| 위치 | 포함 필드 | 제외·마스킹 필드 |
| --- | --- | --- |
| Tool 입력 | | |
| ToolResult | | |
| Card DTO | | |
| LLM Summary | | |
| trace/log | | |

## 12. 예시와 검수 기준

### 정상 결과

```json
{}
```

### 부분 결과·부족 정보

```json
{}
```

### 결과 없음

```json
{}
```

### 입력 오류

```json
{}
```

### 외부 장애·저장 데이터 대체

```json
{}
```

- [ ] 입력 타입·필수·범위 검증
- [ ] enum에 없는 값 거절
- [ ] 금액·비율·날짜 단위 검증
- [ ] 정상·부분·결과 없음 검증
- [ ] 판정·계산 규칙 검증
- [ ] `rule_version`·`data_version` 기록
- [ ] ToolResult와 Card DTO 수치·판정 일치
- [ ] LLM Summary 최소 정보·마스킹
- [ ] 권한 없는 리소스 조회 차단
- [ ] 외부 API 타임아웃·재시도·대체
- [ ] 로그 개인정보 미노출
````

### 팀 확인 항목

- [ ] 금액은 원 단위 정수로 통일한다.
- [ ] 모듈 간 지역 연결은 법정동·시군구 코드를 사용한다.
- [ ] `OK`, `NO_RESULT`, `NEED_MORE_INFO`를 공통 결과 상태로 사용한다.
- [ ] 오류 kind 6종과 공통 오류 코드를 사용한다.
- [ ] ToolResult, Card DTO, LLM Summary를 분리한다.
- [ ] P0 Agent Tool은 읽기 전용으로 둔다.
- [ ] 사용자 ID와 권한은 server context가 제공한다.
- [ ] Tool은 reason code와 구조화된 근거를 우선 반환한다.
- [ ] 외부 API는 10초 타임아웃 후 최대 1회 재시도한다.
- [ ] 공통 응답 형식과 Runtime 메타데이터를 분리한다.
