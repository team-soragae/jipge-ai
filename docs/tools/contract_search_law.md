# `contract_search_law` Tool 입출력 명세 초안

> 보고서 질문에 법령 근거를 붙이기 위한 RAG Tool 초안이다. 보고서 질문의 법령 근거는 정책정의서 v2.1의 결정이며, 보고서와 무관한 일반 법령 질문까지 지원할지는 화영·소민이 정한다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당 | 화영 |
| 상태 | 초안 |
| Task | `ASK_RISK_REPORT`, 일반 법령 Task는 미확정 |
| 관련 | NFR-005·018·031 |
| 회원 전용 | 보고서 질문은 예, 일반 질문은 미확정 |
| 읽기 전용 | 예 |
| 함수 | `async def contract_search_law(req: ContractLawSearchRequest) -> ToolResult[ContractLawSearchData]` |

하는 일: 질문과 관련된 공식 임대차 법령 원문 문단과 출처 검색.

하지 않는 일: 보고서 조회, 법률 자문, 계약 여부 판단, 답변 문장 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 대화 맥락을 포함한 완결 질문 생성 |
| 필수 state | `question` |
| 권한 | 보고서 질문이면 회원 전용 Task에서 호출 |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | 법령 chunk·embedding·버전 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 설명 |
| --- | --- | --- | --- | --- |
| `question` | `str` | 예 | 아니요 | 완결된 검색 질문 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `question` | `str` | 예 | 아니요 | - | 길이 제한 확인 | - | LLM_ARGUMENT | 검색 질문 |
| `law_codes` | `list[str]` | 아니요 | 아니요 | allowlist 전체 | 법령 code | - | `[ADAPTER_DERIVED, DEFAULT]` | 검색 범위 |
| `top_k` | `int` | 예 | 아니요 | 설정값 | `[담당자 확인 필요]` | 개 | SERVER_CONTEXT | 검색 개수 |
| `as_of_date` | `date` | 예 | 아니요 | 실행 기준일 | ISO date | 날짜 | SERVER_CONTEXT | 법령 기준일 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 데이터 버전 |

## 5. 처리 규칙과 버전

1. 질문을 임대차 법령 검색용으로 정규화한다.
2. 공식 법령·공식 해설 allowlist에서만 검색한다.
3. 관련 원문 문단을 점수순으로 반환한다.
4. 출처가 없으면 `NO_RESULT`다.
5. 폐지·개정 법령은 기준일과 버전을 표시한다.

- `rule_version`: 사용하지 않으면 `null`
- `data_version`: 법령 인덱스 snapshot

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `passages` | `list[LawPassage]` | 예 | 관련 원문 |

`LawPassage`: text, 법령 code·명, 조항, URL, 시행일·기준일, chunk ID, 내부 score. score는 Card·LLM에서 제외한다.

## 7. Card DTO

기본적으로 별도 카드를 만들지 않고 위험분석 답변의 citation으로 사용한다. 법령 카드가 필요하면 별도 type과 검수 범위를 합의한다.

## 8. LLM Summary

전달: 원문 문단, 법령명, 조항, URL, 기준일.

제외: embedding, 검색 score, 내부 chunk 메타, 질문과 무관한 원문 문단.

LLM은 원문 문단에 없는 법적 결론을 추가하지 않는다.

## 9. 부족 정보와 reason code

question이 없으면 Adapter가 `MISSING_REQUIRED_VALUE` 입력 오류를 만들고 Tool을 호출하지 않는다.

결과 없음 reason code: `CONTRACT_NO_LAW_PASSAGE`.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| INPUT | `MISSING_REQUIRED_VALUE` | 아니요 | 질문 없음 |
| INPUT | `CONTRACT_UNSUPPORTED_LAW_SCOPE` | 아니요 | 지원 범위 밖 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | 검색 저장소 장애 |
| TRANSIENT | `TIMEOUT` | 1회 | 검색 초과 |

## 11. 개인정보와 로그

법령 데이터는 공개 데이터지만 질문에 보고서 정보가 섞일 수 있다. Adapter가 주소·개인 이름을 제거한 검색 질문을 전달한다. 로그에는 질문 원문을 남기지 않는다.

## 12. 예시와 검수 기준

아래 JSON은 `data` 간단 예시다. 실제 ToolResult는 공통 응답 형식을 사용한다.

```json
{
  "status": "OK",
  "data": {
    "passages": [{"text": "...", "law_name": "주택임대차보호법", "article": "제3조의2", "url": "https://www.law.go.kr/..."}]
  }
}
```

- [ ] 공식 출처 allowlist
- [ ] 기준일·법령 버전
- [ ] 검색 품질 평가셋
- [ ] 근거 없을 때 답변 생성 금지
- [ ] 질문 내 개인정보 제거
- [ ] `[담당자 확인 필요]` 일반 법령 질문·top-k·출처 범위
