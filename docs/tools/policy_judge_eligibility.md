# `policy_judge_eligibility` Tool 입출력 명세 초안

> 기존 용현 명세를 v2.1 기준으로 재구성한 제안이다. 용현은 정책 범위·입력·reason code·근거 구조를 수정할 수 있다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | 용현 |
| 상태 | 초안 |
| Task | `JUDGE_ELIGIBILITY`, `SIMULATE_ELIGIBILITY` |
| 관련 | REQ-033~038, D-30~33, NFR-005·018 |
| 회원 전용 | 아니요 |
| 읽기 전용 | 예 |
| 함수 | `async def policy_judge_eligibility(req: PolicyJudgeRequest) -> ToolResult[PolicyJudgeData]` |

하는 일: 규칙 판정, 고정 근거, 부족 정보, What-if 차이, 월세 지원 주거비 비교.

하지 않는 일: 실제 수급 확정, 자유 질문 RAG, 사용자 답변 생성, 프로필 저장.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | profile·state·overrides 조립 |
| 필수 state | 없음, 부분 판정 허용 |
| 권한 | 비회원 사용 가능 |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | 정책 규칙 버전·고정 근거 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 기본값 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `policy_ids` | `list[str]` | 아니요 | 아니요 | P0 전체 | 판정 정책 |
| `overrides` | `dict[state_path, JSON]` | What-if | 예 | `null` | 가정으로 바꿀 값만 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `policy_ids` | `list[str]` | 예 | 아니요 | P0 전체 | 정책 ID | - | `[LLM_ARGUMENT, DEFAULT]` | 대상 정책 |
| `person.birth_date` | `date` | 아니요 | 예 | `null` | ISO date | 날짜 | `[SESSION_STATE, PROFILE]` | 생년월일 |
| `person.residence_sigungu_code` | `str` | 아니요 | 예 | `null` | 5자리 | - | `[SESSION_STATE, PROFILE]` | 거주지 |
| `person.owns_home` | `bool` | 아니요 | 예 | `null` | bool | - | `[SESSION_STATE, PROFILE]` | 주택 소유 |
| `person.household_size` | `int` | 아니요 | 예 | `null` | 1 이상 | 명 | `[SESSION_STATE, PROFILE]` | 가구원 수 |
| `person.household_monthly_income_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | `[SESSION_STATE, PROFILE]` | 가구 월소득 |
| `person.total_assets_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | `[SESSION_STATE, PROFILE]` | 총자산 |
| `person.car_value_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | `[SESSION_STATE, PROFILE]` | 자동차가액 |
| `person.marital_status` | enum | 아니요 | 예 | `null` | `[담당자 확인 필요]` | - | `[SESSION_STATE, PROFILE]` | 혼인 상태 |
| `housing.sigungu_code` | `str` | 아니요 | 예 | `null` | 5자리 | - | SESSION_STATE | 집 위치 |
| `housing.deposit_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | SESSION_STATE | 보증금 |
| `housing.monthly_rent_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | SESSION_STATE | 관리비 제외 월세 |
| `housing.maintenance_fee_krw` | `int` | 아니요 | 예 | `null` | 0 이상 | 원 | SESSION_STATE | 주거비 비교용 관리비 |
| `received_policy_ids` | `list[str]` | 아니요 | 아니요 | `[]` | 정책 ID | - | `[SESSION_STATE, PROFILE]` | 중복 수혜 판정 |
| `overrides` | `dict` | 아니요 | 예 | `null` | 공통 state path | - | LLM_ARGUMENT | What-if 전용 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 기준일·규칙 버전 |

`[담당자 확인 필요]` 기존 명세의 군 복무·부모 소득·수급 상태 등 추가 필드의 정책별 필요성과 state 경로.

## 5. 처리 규칙과 버전

1. 정책별 입력을 규칙 필드로 매핑한다.
2. 조건별 PASS/FAIL/UNKNOWN을 계산한다.
3. FAIL 우선으로 정책 상태를 집계한다.
4. 중복 수혜 규칙을 적용한다.
5. 규칙 버전에 고정된 근거를 연결한다.
6. 월세 지원 충족 결과에 주거비 비교를 추가한다.
7. What-if이면 원래 결과와 `changes`를 만든다.

- `rule_version`: 정책 기준 연도·공고일·소득표 연도 식별자
- `data_version`: 정책·공고 snapshot
- 기준일: 실행 컨텍스트

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `policies` | `list[PolicyEligibility]` | 예 | 정책별 결과 |
| `cost_comparisons` | `list[HousingCostComparison]` | 예 | 해당 없으면 `[]` |

`PolicyEligibility`: 정책 ID·이름, 상태, matched tier, 조건별 result·required·safe_actual·reason code·근거, benefit, notice, apply URL, required docs, What-if changes. 정책 내부에는 별도 `missing_fields`를 두지 않는다.

공통 응답 형식의 `missing_fields`는 모든 정책의 누락을 `(path, reason_code)`로 중복 제거하고, 해당 정책 ID를 `required_by`에 모은 `MissingField` 객체 목록이다.

`HousingCostComparison`: 정책 ID, 지원 전·후 월 주거비, 월 지원액, 지원 기간, 계산 code, 실제 수급 확정 아님 플래그.

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| type | 실제 조건: `PolicyResultCard`(지원 전후 주거비 비교 포함, D-33) / What-if: `WhatIfResultCard`. `[담당자 확인 필요]` 탭 실행 `HousingCostCompareCard`를 채팅에서도 쓰는지(용현) |
| schema version | `1` (초안) |
| 제외 | 내부 규칙식, 소득·자산 원값, 검색 score |
| 마스킹 | 사용자 실제값은 필요한 범위만 표시 |
| fallbackText | `[담당자 확인 필요]` 카드 한두 문장 요약 템플릿(500자 이내, LLM 미사용) |

## 8. LLM Summary

전달: 정책 상태, 조건별 reason code·`safe_actual`, root `missing_fields`, benefit, 고정 근거, 주거비 비교.

`safe_actual`은 비민감 표시값만 허용한다. 소득·자산은 원값 대신 구간·상한 대비 결과만 전달한다. 전체 profile, 내부 규칙식, 다른 사용자 정보는 제외한다.

## 9. 부족 정보와 reason code

`missing_fields.path`는 공통 state 경로를 쓴다. 정책별 required_by를 포함한다.

| code 예시 | 의미 |
| --- | --- |
| `POLICY_AGE_WITHIN_RANGE` | 나이 충족 |
| `POLICY_INCOME_UNKNOWN` | 소득 정보 부족 |
| `POLICY_ASSET_LIMIT_EXCEEDED` | 자산 기준 초과 |
| `POLICY_DUPLICATE_BENEFIT` | 중복 수혜 제한 |

`[담당자 확인 필요]` 실제 정책별 reason code 표.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| INPUT | `INVALID_INPUT` | 아니요 | 타입·범위·조합 오류 |
| NOT_FOUND | `POLICY_RULE_NOT_FOUND` | 아니요 | 요청 정책 규칙 없음 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | 외부 근거 조회 실패 |
| INTERNAL | `INTERNAL_ERROR` | 아니요 | 예상하지 못한 오류 |

부족 정보는 오류가 아니라 `NEED_MORE_INFO` 결과다.

## 11. 개인정보와 로그

| 위치 | 포함 | 제외 |
| --- | --- | --- |
| Request | 판정에 필요한 값 | 프로필 전체·user_id |
| ToolResult | 판정·근거·필요한 실제값 | 불필요한 개인정보 |
| Card | 상태·사유·지원 정보 | 소득·자산 원값 |
| LLM | 결과·구간·missing fields | 원본 민감정보 |
| log | ID·상태·버전·시간 | 입력 원값·전체 결과 원문 |

## 12. 예시와 검수 기준

아래 JSON은 필드 검토용 간단 예시다. 실제 결과는 공통 응답 형식을 사용하고 `missing_fields`는 root에 `MissingField` 객체로 둔다.

```json
{
  "status": "NEED_MORE_INFO",
  "data": {
    "policies": [{"policy_id": "SEOUL_YOUTH_MONTHLY_RENT", "status": "NEED_MORE_INFO"}],
    "cost_comparisons": []
  },
  "missing_fields": [{"path": "conditions.income.householdMonthlyKrw", "reason_code": "POLICY_INCOME_UNKNOWN", "required_by": ["SEOUL_YOUTH_MONTHLY_RENT"]}]
}
```

- [ ] 정답 입력 기준 규칙 테스트 100%
- [ ] FAIL/UNKNOWN/PASS 집계 경계
- [ ] 동일 rule version의 근거 일치
- [ ] What-if가 state를 변경하지 않음
- [ ] 중복 수혜 규칙
- [ ] 관리비 포함 주거비 계산
- [ ] 소득·자산 원값 LLM 제외
- [ ] `[담당자 확인 필요]` P0 정책·입력·reason code·버전 형식
