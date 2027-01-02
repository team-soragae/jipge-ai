# `policy_search_notices` Tool 입출력 명세 초안

> 기존 용현 명세의 FIND_NOTICES와 QUESTION을 하나의 Tool로 옮긴 초안이다. 공고 조회와 자유 질문 RAG를 한 Tool에 두는 것은 D-33의 결정이며, 용현은 내부 operation과 입력 구조를 변경할 수 있다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | 용현 |
| 상태 | 초안 |
| Task | `FIND_NOTICES`, `SEARCH_NOTICE_TEXT` |
| 관련 | REQ-028·035·036, D-29·31~33 |
| 회원 전용 | 아니요 |
| 읽기 전용 | 예 |
| 함수 | `async def policy_search_notices(req: PolicySearchRequest) -> ToolResult[PolicySearchData]` |

하는 일: 지역별 공고 목록 조회, 공고문 자유 질문 원문 문단 검색.

하지 않는 일: 자격 판정, 지원금 계산, 검색 근거 밖 답변 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 추천 결과의 시군구 코드 또는 사용자 질문 정규화 |
| 필수 state | 공고 목록은 없음, 원문 문단 검색은 question |
| 권한 | 비회원 가능 |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | 공고 DB, 공고문 chunk·embedding |

## 3. Task 인자

| Task | 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- | --- |
| FIND_NOTICES | `district_codes` | `list[str]` | 아니요 | 비면 서울 전체 |
| SEARCH_NOTICE_TEXT | `question` | `str` | 예 | 완결된 질문 |
| SEARCH_NOTICE_TEXT | `policy_ids` | `list[str]` | 아니요 | 검색 범위 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `operation` | enum | 예 | 아니요 | - | `LIST_NOTICES`, `SEARCH_PASSAGES` | - | ADAPTER_DERIVED | Task→Adapter 매핑 |
| `district_codes` | `list[str]` | 조건부 | 아니요 | `[]` | 5자리 | - | `[LLM_ARGUMENT, PREVIOUS_RESULT]` | 구 목록 |
| `question` | `str` | 조건부 | 예 | `null` | 길이 제한 확인 | - | LLM_ARGUMENT | 검색 질문 |
| `policy_ids` | `list[str]` | 아니요 | 아니요 | `[]` | 정책 ID | - | LLM_ARGUMENT | 검색 범위 |
| `top_k` | `int` | 원문 문단 검색 시 | 아니요 | 설정값 | `[담당자 확인 필요]` | 개 | SERVER_CONTEXT | 검색 개수 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 데이터 버전 |

## 5. 처리 규칙과 버전

`LIST_NOTICES`:

1. 코드 중복 제거. 서울 25개 구 코드가 아니면 `POLICY_INVALID_DISTRICT_CODE`
2. 모집 중 또는 30일 안에 시작하는 공고 조회. 상태는 저장값 대신 기준일(`evaluation_date`)과 접수 기간으로 다시 계산한다(상시 모집·기간 없는 공고는 저장값)
3. 구별 최대 3건. 판정 대상 청년 정책 공고(`policy_id` 있음)를 먼저, 그다음 마감 임박순(마감일 없는 공고는 뒤, 같으면 시작일·ID순). SH·LH 공고가 마감이 빨라 청년 공고를 밀어내지 않게 한다(ai #54 후속)
4. 없으면 가장 최근 공고 1건(`is_previous=true`)과 다음 모집 예상 달(`expected_next_month`: 공고일의 같은 달을 해마다 더해 기준일 달 이후가 되는 첫 달)
5. 서울 전체 공고(`district` NULL)는 `district_codes`가 비었을 때만 마지막에 한 묶음(최대 5건, 같은 순서·대체 규칙)으로 넣는다. 구를 주면 그 구 공고만 돌려준다(서울 전체 공고가 그 구 공고처럼 보이고, 다른 구를 찾아도 같은 공고가 반복되었다)
6. `district_codes`가 비면 모집 중 공고가 있는 구만 코드순으로 보여 주고, 구별 최근 공고 대체는 하지 않는다
7. 결과 순서: 구를 주면 요청한 구 순서, 비면 구 코드순 → 서울 전체
8. 서울주거포털 정책 안내 페이지(`notice_id`가 `GUIDE_`로 시작)는 공고가 아니라서 목록에서 뺀다(ai #52)

`SEARCH_PASSAGES`:

1. 질문·정책 필터 적용
2. 공고문 chunk 검색
3. 점수(1 - 코사인 거리)가 0.70 미만인 문단은 관련 없다고 보고 뺀다(자료에 없는 질문에 엉뚱한 문단이 나오지 않게. 2027-01-01 측정값으로 정했고 평가 후 다시 정한다)
4. 같은 문서·같은 조항의 바로 뒤 문단, 그다음 앞 문단을 `content`에 붙인다(합쳐 2,000자 이하). 표나 조건이 청크 경계에서 끊겨도 기준 숫자가 빠지지 않게 한다. `chunk_id`·`page`·`score`는 찾은 문단 기준이고, 앞 순위 문단에 이미 붙어 나온 청크는 따로 반환하지 않는다
5. 상위 원문 문단과 출처 반환
6. 남은 근거가 없으면 `NO_RESULT`

검색 대상 문서(ai #52, 목록은 `app/domains/policy/batch/sources.yaml`):

- 공고문: 서울시·국토부 청년월세, SH·LH 서울 공고. 원문 PDF는 사람이 받는다(SH·LH는 robots.txt로 봇 수집 금지)
- 안내 페이지(서울주거포털 정책 안내, 주택도시기금 대출 상품 안내): `notice_id`가 `GUIDE_`, 출처 문서명(`source_title`)이 `[포털 안내] ` 또는 `[주택도시기금 안내] `처럼 `[… 안내] `로 시작한다. 안내와 공고문 내용이 다르면 공고문을 우선해 답한다
- 쪽 번호가 없는 문서(안내 페이지 md, hwpx)는 `page`가 `null`이다

- `rule_version`: 사용하지 않으면 `null`
- `data_version`: 목록은 `notices:<가장 최근 수집일 YYYY-MM-DD>`(공고 없으면 `null`), 검색은 `<청크 버전>:<임베딩 모델>`(예: `chunk-v2:gemini-embedding-001`)

## 6. ToolResult 출력

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `notices` | `list[Notice]` | 예 | 목록 작업 외에는 `[]` |
| `passages` | `list[NoticePassage]` | 예 | 검색 작업 외에는 `[]` |

`Notice`: `notice_id`, `policy_id`, `provider`, `title`, `district`, `sigungu_code`(서울 전체는 둘 다 `null`), `notice_date`, `apply_start`, `apply_end`, `apply_status`(기준일로 다시 계산), `is_previous`, `expected_next_month`(YYYY-MM, 최근 공고일 때만), `url`.

`NoticePassage`: 원문, 공고명, 페이지·조항·chunk ID, URL. 검색 score는 ToolResult에만 보존 가능하며 Card·LLM에는 제외한다.

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| type | `NoticeListCard` |
| schema version | `1` (초안) |
| 제외 | 검색 score·embedding·내부 chunk 메타 |
| 표시 | 공고명·지역·접수기간·상태·링크·최근/예상 안내 |
| fallbackText | `[담당자 확인 필요]` 카드 한두 문장 요약 템플릿(500자 이내, LLM 미사용) |

원문 문단 검색은 별도 카드 없이 답변 근거로만 사용할 수 있다. `[담당자 확인 필요]`

## 8. LLM Summary

목록: 공고명, 지역, 접수 상태·기간, URL, 이전 공고·예상 시기.

검색: 원문 문단, 제목, 페이지·조항, URL.

근거가 없으면 답변을 생성하지 않도록 빈 결과 상태를 전달한다.

## 9. 부족 정보와 reason code

| 조건 | 처리 |
| --- | --- |
| district_codes 없음 | 서울 전체 조회, 부족 정보 아님 |
| 원문 문단 검색인데 question 없음 | Adapter 입력 오류, Tool 미호출 |

| reason code | severity | 조건 |
| --- | --- | --- |
| `POLICY_USING_PREVIOUS_NOTICE` | INFO | 한 묶음이라도 최근 공고로 대신 보여 줌 |
| `POLICY_NO_ACTIVE_NOTICE` | INFO | 요청한 구 중 공고가 하나도 없는 구가 있거나, 결과가 0건(`NO_RESULT`) |
| `POLICY_NO_SUPPORTING_PASSAGE` | INFO | 원문 검색 결과 0건(`NO_RESULT`) |

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| INPUT | `POLICY_INVALID_DISTRICT_CODE` | 아니요 | 코드 오류 |
| INPUT | `MISSING_REQUIRED_VALUE` | 아니요 | 검색 질문 없음 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | 공고 데이터 장애 |
| TRANSIENT | `TIMEOUT` | 1회 | 검색 시간 초과 |

공고 저장 데이터가 있으면 기준일과 warning을 포함해 정상 결과로 대체한다.

## 11. 개인정보와 로그

사용자 개인정보를 입력·결과에 포함하지 않는다. 로그에는 질문 원문을 남기지 않고 request ID, operation, 필터 개수, 결과 개수, 상태, 시간만 남긴다.

턴 기록(`trace.searches`)에는 SEARCH_PASSAGES 한 번마다 점수로 거르기 전 결과를 남긴다. 찾은 개수·최고 점수·문서 ID와, 찾은 문단마다 위치(`hits`: 문서 ID·쪽·조항·점수·Tool이 돌려줬는지)를 검색 순위대로 남긴다. 질문과 문단 내용은 남기지 않는다. 답변이 틀렸을 때 검색 결과 탓인지 답변 생성 탓인지 가르는 데 쓴다.

## 12. 예시와 검수 기준

아래 JSON은 `data` 간단 예시다. 실제 ToolResult는 공통 응답 형식을 사용한다.

```json
{
  "status": "OK",
  "data": {
    "notices": [{"notice_id": "notice_1", "sigungu_code": "11440", "apply_status": "UPCOMING"}],
    "passages": []
  }
}
```

- [x] 구별 최대 3건(서울 전체 5건)·청년 정책 공고 우선·마감 임박순
- [x] 서울 전체 공고 중복 제거
- [x] 최근 공고·예상 시기 대체 안내
- [ ] 원문 문단 Recall@5 평가
- [ ] 근거 없는 답변 방지
- [ ] `[담당자 확인 필요]` top-k·일반 공고 범위
