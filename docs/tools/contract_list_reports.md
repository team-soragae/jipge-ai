# `contract_list_reports` Tool 입출력 명세 초안

> **P1 후보.** 요구사항에 채팅 이력 목록이 없어 P0에서는 구현하지 않는다. P0의 이력 조회는 위험분석 이력 화면(S08, REQ-046)과 대화 카드가 담당한다. 아래는 P1에서 추가할 때를 위한 참고 초안이며 지금 검토하지 않아도 된다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당 | 화영(도메인), 소민(Adapter), 현식(기존 인터페이스 확인) |
| 상태 | P1 후보 |
| Task | `LIST_RISK_REPORTS` |
| 관련 | REQ-046, D-23, NFR-002·031 |
| 회원 전용 | 예 |
| 읽기 전용 | 예 |
| 함수 | `async def contract_list_reports(req: ContractListReportsRequest) -> ToolResult[ContractReportListData]` |

하는 일: 본인의 위험분석 이력을 최근순의 선택용 요약으로 조회한다.

하지 않는 일: 상세 보고서 반환, 위험분석 실행, 삭제, 법령 검색.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 없음 |
| 필수 state | 없음 |
| 권한 | 로그인·본인 범위 검증 |
| 사용자 ID | server context 제공, LLM 비노출 |
| 필요성 | 채팅에서 “전에 분석한 집 보여줘” 지원 시 |

## 3. Task 인자

LLM이 생성하는 인자는 없다. 페이지 크기와 cursor는 Runtime이 관리한다. 현재 목록 인터페이스가 pagination을 지원하지 않으면 첫 구현에서는 cursor 없이 제한된 최근 목록만 사용한다.

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cursor` | `str` | 아니요 | 예 | `null` | 서버 발급 cursor | - | SERVER_CONTEXT | 지원 시 다음 페이지 |
| `limit` | `int` | 예 | 아니요 | 설정값 | 기본·상한 확인 | 개 | SERVER_CONTEXT | 최근 목록 수 |
| `auth_context` | 인증 정보 객체 | 예 | 아니요 | - | 인증 context | - | SERVER_CONTEXT | 인증 사용자 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 기준일 |

## 5. 처리 규칙과 버전

1. 인증된 사용자의 보고서만 조회한다.
2. 최신 분석부터 정렬한다.
3. 선택에 필요한 최소 요약만 반환한다.
4. 상세 주소와 개인 이름을 마스킹한다.
5. 원본 보고서와 다운로드 URL은 기본 목록 결과에서 제외한다.

- `rule_version`: 사용하지 않으면 `null`
- `data_version`: 목록 snapshot 또는 `null`

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `reports` | `list[ReportSummary]` | 예 | 최신순 |
| `next_cursor` | `str|null` | 예 | 다음 페이지 |

`ReportSummary`: `analysis_results.id`인 result ID, 마스킹 주소, 전체 3단계 결과, 결과별 개수, 분석 시각. 보증금·월세 표시 여부는 P1 착수 때 정한다.

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| type | `CONTRACT_REPORT_LIST` 제안 |
| schema version | `1` (초안) |
| 제외 | 상세 finding, 원본 보고서, 내부 cursor |
| 마스킹 | 상세 주소·개인 이름 |

화면 전용 목록과 중복이면 카드·Tool 자체를 제외할 수 있다.

## 8. LLM Summary

전달: 구분 가능한 마스킹 주소, 전체 등급, 분석일. `result_id`는 자연어 LLM context가 아니라 선택 버튼 데이터로 전달한다.

제외: 상세 finding, 금액 원값(선택에 필요 없으면), 파일 URL, 원본 보고서.

## 9. 부족 정보와 reason code

필수 사용자 입력은 없다. 결과가 없으면 `NO_RESULT`와 `reports: []`를 반환한다.

reason code 제안: `CONTRACT_NO_REPORTS`.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| AUTH | `AUTHENTICATION_REQUIRED` | 아니요 | 비회원 |
| INPUT | `CONTRACT_INVALID_CURSOR` | 아니요 | cursor 오류 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | 조회 일시 실패 |

## 11. 개인정보와 로그

목록·카드·LLM에는 상세 주소와 개인 이름을 포함하지 않는다. 로그에는 사용자 ID, 주소, 보고서 내용을 남기지 않고 요청 ID, 결과 개수, 상태, 시간만 남긴다.

## 12. 예시와 검수 기준

아래 JSON은 `data` 간단 예시다. 실제 ToolResult는 공통 응답 형식을 사용한다.

```json
{
  "status": "OK",
  "data": {
    "reports": [{"result_id": "res_01JEXAMPLE", "address_masked": "서울시 마포구 월드컵로 ***", "overall_level": "NEEDS_REVIEW", "created_at": "2026-12-10T03:40:00Z"}],
    "next_cursor": null
  }
}
```

- [ ] 본인 결과만 조회
- [ ] 최신순·pagination
- [ ] 목록 최소 필드와 마스킹
- [ ] 빈 목록은 `NO_RESULT`
- [ ] P1 착수 때 결정: 표시 금액·limit
