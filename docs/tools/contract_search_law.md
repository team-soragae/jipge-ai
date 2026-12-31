# `contract_search_law` Tool 입출력 명세

> 보고서 질문에 법령 근거를 붙이기 위한 RAG Tool이다. 보고서 질문의 법령 근거는 정책정의서 v2.1의 결정이다. 보고서와 무관한 일반 법령 질문은 P0에서 지원하지 않는다(OCR·위험분석 설계서 10.2절).

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당 | 화영 |
| 상태 | 구현(ai #67). Agent 연결 전 |
| Task | `ASK_RISK_REPORT` |
| 관련 | NFR-005·018·031 |
| 회원 전용 | 예(보고서 질문) |
| 읽기 전용 | 예 |
| 함수 | `async def contract_search_law(req: LawSearchRequest) -> ToolResult[LawSearchData]` (`app/domains/contract/tools.py`, 검색은 `law/search.py`) |

하는 일: 질문과 관련된 공식 임대차 법령 원문 문단과 출처 검색.

하지 않는 일: 보고서 조회, 법률 자문, 계약 여부 판단, 답변 문장 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 대화 맥락을 포함한 완결 질문 생성 |
| 필수 state | `question` |
| 권한 | 보고서 질문이면 회원 전용 Task에서 호출 |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | `contract_law_chunks`(조항 118개). `python -m app.domains.contract.law.load_law`로 저장한다 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 설명 |
| --- | --- | --- | --- | --- |
| `question` | `str` | 예 | 아니요 | 완결된 검색 질문 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `question` | `str` | 예 | 아니요 | - | 1~500자 | - | LLM_ARGUMENT | 법령에서 찾을 쟁점을 쓴 질문. 상황은 넣고 주소·개인 이름·금액은 넣지 않는다 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | `evaluation_date`(기준일). 버전 두 개는 비워도 된다 |

검색 범위(법령 4종)와 개수(5개)는 서버가 정한다. 입력으로 받지 않는다.

## 5. 처리 규칙과 버전

1. 질문을 `gemini-embedding-001`(1536차원)로 임베딩한다. 저장할 때와 같은 모델이다.
2. 저장된 조항 전체와 코사인 거리를 비교해 가까운 순서로 5개를 돌려준다. 118개뿐이라 벡터 인덱스는 쓰지 않는다.
3. 조항 원문을 자르거나 고치지 않고 출처·시행일과 함께 돌려준다.
4. 저장된 조항이 하나도 없으면 결과 없음이 아니라 오류다. 법령을 저장하지 않은 서버이기 때문이다.

검색 범위는 주택임대차보호법·시행령 전체, 민법 전세권·저당권, 신탁법 7개 조항이다. 모두 국가법령정보센터 원문이다.

> [확인] 가까운 정도(score)의 하한은 정하지 않았다. 법령과 상관없는 질문에도 5개가 나온다. 하한을 정하면 그보다 먼 결과는 `NO_RESULT`로 돌려준다. 그전에는 질문과 맞지 않는 조항을 답변 근거로 쓰지 않도록 답변 규칙에서 막는다.

- `rule_version`: 규칙을 쓰지 않아 `null`
- `data_version`: `law:<법령을 저장한 날>`. 예: `law:2026-12-28`

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `passages` | `list[LawPassage]` | 예 | 관련 원문 |

`LawPassage`: `chunk_id`(`HOUSING_LEASE_ACT:제3조의2`), `law_code`, `law_name`, `article`, `title`, `text`(원문), `url`, `effective_date`(시행일), `score`. score는 Card·LLM에서 제외한다.

`basis.sources`에도 같은 순서로 법령명·조항·URL·시행일·chunk ID를 넣는다.

## 7. Card DTO

기본적으로 별도 카드를 만들지 않고 위험분석 답변의 citation으로 사용한다. 법령 카드가 필요하면 별도 type과 검수 범위를 합의한다.

## 8. LLM Summary

전달: 원문 문단, 법령명, 조항, URL, 기준일.

제외: embedding, 검색 score, 내부 chunk 메타, 질문과 무관한 원문 문단.

LLM은 원문 문단에 없는 법적 결론을 추가하지 않는다.

## 9. 부족 정보와 reason code

question이 없으면 Adapter가 `MISSING_REQUIRED_VALUE` 입력 오류를 만들고 Tool을 호출하지 않는다.

결과 없음은 score 하한을 정하기 전까지 나오지 않는다(5절).

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| INPUT | `MISSING_REQUIRED_VALUE` | 아니요 | 질문 없음 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | 임베딩 API 실패·10초 초과, DB 장애, 저장된 법령 없음 |

Tool 안에서는 재시도하지 않는다. 재시도는 Agent Runtime이 한다(공통 계약 8·9절).

## 11. 개인정보와 로그

법령 데이터는 공개 데이터지만 질문에 보고서 정보가 섞일 수 있다. 질문은 외부 임베딩 API로 보내므로 Adapter가 주소·개인 이름을 제거한 검색 질문을 전달한다. 로그와 오류 메시지에는 질문 원문을 남기지 않는다.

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

- [x] 공식 출처만 검색
- [x] 시행일·저장 버전 표시
- [x] 검색 품질 평가셋(`evals/contract/datasets/law_search.jsonl`, 질문 30개, Recall@5 0.917)
- [ ] 근거 없을 때 답변 생성 금지(답변 규칙)
- [ ] 질문 내 개인정보 제거(Adapter)
- [ ] score 하한
