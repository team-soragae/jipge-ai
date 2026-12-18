# `contract_get_report` Tool 입출력 명세 초안

> 보고서 기반 질문을 위해 제안한 읽기 전용 Tool이다. 세부 필드는 화영이 검토한다. 보고서는 Spring 내부 API로 읽으며, 이 API 추가는 현식 확인 전까지 제안이다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당 | 화영(도메인), 소민(Adapter), 현식(기존 인터페이스 확인) |
| 상태 | 초안 |
| Task | `ASK_RISK_REPORT` |
| 관련 | REQ-044·046, D-22·23, NFR-005·031 |
| 회원 전용 | 예 |
| 읽기 전용 | 예 |
| 함수 | `async def contract_get_report(req: ContractGetReportRequest) -> ToolResult[ContractReportData]` |

하는 일: 인증된 사용자가 선택한 위험분석 보고서에서 질문에 필요한 구조화 결과를 조회한다.

하지 않는 일: OCR·위험분석 실행, 보고서 수정, 법령 검색, 계약 여부 판단, 사용자 답변 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 보고서 카드·최근 맥락·목록에서 위험분석 `result_id` 선택 |
| 필수 state | `result_id` |
| 권한 | Spring 내부 API가 `member_id`로 본인 소유권 검증 |
| 사용자 ID | LLM 인자 금지, server context 제공 |
| 의존 결과 | `contract_search_law`와 항상 병렬 실행 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 설명 |
| --- | --- | --- | --- | --- |
| `result_id` | `str` | 예 | 아니요 | 선택 action이 전달하는 `analysis_results.id` (`res_` + ULID) |
| `question` | `str` | 예 | 아니요 | Adapter가 필요한 보고서 항목을 정하는 데 사용. `[담당자 확인 필요]` Domain 조회 요청에도 전달할지 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `source_result_id` | `str` | 예 | 아니요 | - | `res_` + ULID | - | `[LLM_ARGUMENT, PREVIOUS_RESULT]` | Task의 `result_id`를 Adapter가 기존 결과 참조로 명시해 전달 |
| `requested_sections` | `list[str]` | 아니요 | 아니요 | `[]` | allowlist section | - | ADAPTER_DERIVED | 질문 관련 섹션 |
| `auth_context` | 인증 정보 객체 | 예 | 아니요 | - | 인증 context | - | SERVER_CONTEXT | 사용자 ID·권한, LLM 비노출 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 버전 `null` 허용 | - | SERVER_CONTEXT | 저장된(수정 불가) 결과 조회 context |

## 5. 처리 규칙과 버전

1. Task의 `result_id`와 Tool 입력의 `source_result_id`는 같은 `analysis_results.id`이며 `risk_analyses.id`와 별개의 값이다. 보고서는 Spring 내부 API로 조회한다. `[담당자 확인 필요]` 아래 내부 API 추가(현식).

   ```text
   GET /internal/v1/results/{resultId}?memberId={memberId}
   호출: FastAPI(ai-api)    인증: 서비스 토큰(ai-api)    시간 제한·재시도: 2초 · 1번
   200: 해당 analysis_results의 output (이름 마스킹된 보고서)
   404: 없거나 본인 결과가 아님 (존재 여부를 구분해 노출하지 않음)
   ```

   - FastAPI는 `jipge_back` 스키마의 `analysis_results`를 직접 읽지 않는다(공통 규칙: 다른 스키마 직접 읽기·쓰기 금지).
   - 소유권 검증(`member_id` 비교)은 Spring이 한다. FastAPI는 인증된 사용자 ID만 넘긴다.
   - 사용자용 `GET /api/v1/me/risk-analyses/{id}`는 `risk_analyses.id`와 사용자 쿠키 기준이라 Agent 작업자 호출에 쓰지 않는다.
   - 호출 방향은 기존 내부 API와 같이 FastAPI → Spring 한 방향이다.
2. 보고서가 없거나 공개할 수 없으면 동일한 NOT_FOUND로 처리한다.
3. 내부 API 응답을 Adapter에서 질문 관련 섹션으로 필터링한다. 질문별 부분 조회 API를 새로 요구하지 않는다.
4. 상세 주소와 개인 이름을 마스킹한다.
5. 원본 이미지와 주민번호는 반환하지 않는다.

- 저장된(수정 불가) 결과 조회 예외: Runtime은 버전을 `null`로 전달할 수 있고 Tool은 보고서 생성 당시 `rule_version`·`data_version`을 반환한다.

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `source_result_id` | `str` | 예 | 조회한 기존 `analysis_results.id`; 현재 Tool 실행의 신규 결과 ID가 아님 |
| `address_masked` | `str|null` | 예 | 표시용 마스킹 주소 |
| `overall_level` | 위험분석 enum | 예 | 3단계 결과 |
| `findings` | `list[RiskFinding]` | 예 | 항목별 결과·reason code·근거 |
| `unchecked_items` | `list[str]` | 예 | 등기부만으로 확인 불가 |
| `report_created_at` | datetime | 예 | 분석 시각 |
| `disclaimer_code` | `str` | 예 | 고정 안내 키 |

`RiskFinding`: 항목 code, 결과 enum, 확인된 수치, reason code, 근거, 권장 확인 조치. `[담당자 확인 필요]` 실제 필드.

## 7. Card DTO

기존 보고서 카드가 이미 대화에 있다면 새 카드를 생성하지 않고 LLM Summary만 사용할 수 있다.

새 카드가 필요할 경우 제안:

- type: `RiskReportCard`
- fallbackText: `[담당자 확인 필요]` 마스킹된 주소와 전체 결과만 담은 한두 문장 요약 템플릿
- schema version: `1` (초안)
- 제외: 내부 규칙식, 개인 이름, 상세 주소, 원본 보고서

`[담당자 확인 필요]` 후속 질문에서 카드 재발행 여부.

## 8. LLM Summary

전달: 질문 관련 finding, 전체 등급, 마스킹 주소, 근거, 확인 조치, 확인 불가 항목, 면책 code.

제외: 질문과 무관한 전체 보고서, 원본 이미지, 주민번호, 상세 주소, 개인 이름, 내부 ID.

## 9. 부족 정보와 reason code

| state 경로 | 조건 | code |
| --- | --- | --- |
| `results.contract.resultId` | 보고서 질문 | `CONTRACT_RESULT_ID_REQUIRED` |

보고서가 여러 개인데 대상을 특정할 수 없으면 Tool 호출 전에 주소가 마스킹된 선택지를 묻는다.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| NOT_FOUND | `CONTRACT_REPORT_NOT_FOUND` | 아니요 | 없거나 접근 불가 |
| AUTH | `AUTHENTICATION_REQUIRED` | 아니요 | 로그인 필요 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | Spring 내부 API 일시 실패 |
| INTERNAL | `INTERNAL_ERROR` | 아니요 | 변환 실패 |

같은 `source_result_id` 조회는 읽기 전용이며 재호출에 안전해야 한다. 이 Tool은 신규 `analysis_results`를 만들지 않고 실행 자체는 `request_id`·`turn_id`로 추적한다.

## 11. 개인정보와 로그

| 위치 | 포함 | 제외·마스킹 |
| --- | --- | --- |
| Request | result ID, 인증 context | 질문 원문 로그 금지 |
| ToolResult | 질문 관련 구조화 finding | 원본 이미지·주민번호 |
| Card | 결과 요약 | 상세 주소·개인 이름 |
| LLM | 질문 관련 finding | 전체 보고서·상세 식별정보 |
| log | result ID, 상태, 시간 | 보고서 원문·주소·이름 |

## 12. 예시와 검수 기준

아래 JSON은 `data` 간단 예시다. 실제 ToolResult는 공통 응답 형식을 사용한다.

```json
{
  "status": "OK",
  "data": {
    "source_result_id": "res_01JEXAMPLE",
    "address_masked": "서울시 마포구 월드컵로 ***",
    "overall_level": "NEEDS_REVIEW",
    "findings": [{"code": "MORTGAGE", "level": "NEEDS_REVIEW", "reason_code": "CONTRACT_MORTGAGE_EXISTS"}],
    "unchecked_items": ["선순위 임차인", "세금 체납"]
  }
}
```

- [ ] 본인 소유권 검증
- [ ] 존재·권한 오류 구분 노출 방지
- [ ] 질문 관련 섹션만 LLM 전달
- [ ] 상세 주소·개인 이름 마스킹
- [ ] 수치·판정 원본 일치
- [ ] `[담당자 확인 필요]` 상세 필드·카드 재발행(화영), 내부 API `GET /internal/v1/results/{resultId}?memberId=` 추가(현식)
