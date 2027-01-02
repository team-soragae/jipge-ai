# `contract_get_report` Tool 입출력 명세

> 저장된 위험분석 보고서에서 질문과 관련된 부분만 꺼내는 읽기 전용 Tool이다. 보고서는 Spring 내부 API로 읽는다(jipge-backend에 구현됨). 섹션 구성은 OCR·위험분석 설계서 10.1절을 따르되, 섹션을 비웠을 때의 동작은 4절이 기준이다(설계서는 jipge-docs #84에서 맞춘다).

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당 | 화영(도메인), 소민(Adapter), 현식(기존 인터페이스 확인) |
| 상태 | 구현(ai #67). Agent 연결 전 |
| Task | `ASK_RISK_REPORT` |
| 관련 | REQ-044·046, D-22·23, NFR-005·031 |
| 회원 전용 | 예 |
| 읽기 전용 | 예 |
| 함수 | `async def contract_get_report(req: ReportQueryRequest) -> ToolResult[ReportData]` (`app/domains/contract/tools.py`, 조회는 `risk/report_query.py`) |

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
| `question` | `str` | 예 | 아니요 | Adapter가 필요한 섹션(4절)을 고르는 데 쓴다. Tool에는 넘기지 않는다 |

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `source_result_id` | `str` | 예 | 아니요 | - | `res_` + ULID | - | `[LLM_ARGUMENT, PREVIOUS_RESULT]` | Task의 `result_id`를 Adapter가 기존 결과 참조로 명시해 전달 |
| `requested_sections` | `list[str]` | 아니요 | 아니요 | `[]` | 아래 섹션 표 | - | ADAPTER_DERIVED | 질문 관련 섹션. 전체를 묻거나 맞는 것이 없으면 비운다 |
| `auth_context` | `{ member_id }` | 예 | 아니요 | - | 1 이상 | - | SERVER_CONTEXT | 로그인한 회원 ID(`subject.id`), LLM 비노출 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 버전 `null` 허용 | - | SERVER_CONTEXT | 저장된(수정 불가) 결과 조회 context |

섹션(`requested_sections`):

| section | 돌려주는 것 | 질문 예 |
| --- | --- | --- |
| `SUMMARY` | 전체 등급과 요약. 항상 들어 있어 생략해도 된다 | "결과가 어때?" |
| `FINDING:<code>` | 해당 항목의 결과·이유·근거·권장 조치. code는 `AUCTION`, `SEIZURE`, `PROVISIONAL_SEIZURE`, `PROVISIONAL_REGISTRATION`, `LEASE_REGISTRATION`, `TRUST`, `MORTGAGE`, `JEONSE_RIGHT`, `BUILDING_USE`, `ADDRESS_MATCH` | "근저당이 위험한 거야?" |
| `DEPOSIT_RATIO` | 보증금 비율의 계산식과 시세 기준 | "보증금 비율이 왜 이렇게 나왔어?" |
| `UNCHECKED_ITEMS` | 등기부만으로 확인할 수 없는 항목과 건축물 참고 안내 | "더 확인할 게 있어?" |
| 비움(`[]`) | 문제가 된 항목 전부(`SIGNAL`·`CHECK_NEEDED`·`UNKNOWN`)와 `UNCHECKED_ITEMS` | "이 집 왜 위험해?" |

등기부 주소가 계약할 집과 다르면(`ADDRESS_MATCH`가 `SIGNAL`) 어떤 섹션을 골라도 그 항목을 함께 돌려준다. 다른 집의 등기를 계약할 집의 것처럼 답하지 않게 하기 위해서다. 이때 등기부 항목의 `explanation`에는 계약할 집의 내용이 아닐 수 있다는 문장을, 계산된 보증금 비율에는 정확하지 않은 결과라는 문장을 붙인다.

`summary`에는 위험 신호가 있는 항목, 확인이 필요한 항목, 위험 신호가 없는 항목의 이름을 함께 적는다. 섹션을 고르지 않아도 "압류는 없어?"에 답할 수 있고, 압류만 물어도 가압류가 있다는 것을 알 수 있다.

## 5. 처리 규칙과 버전

1. Task의 `result_id`와 Tool 입력의 `source_result_id`는 같은 `analysis_results.id`이며 `risk_analyses.id`와 별개의 값이다. 보고서는 Spring 내부 API로 조회한다.

   ```text
   GET /internal/v1/results/{resultId}?memberId={memberId}
   호출: FastAPI 작업자   인증: 서비스 토큰(ai-worker)    시간 제한: 2초
   200: 해당 analysis_results의 output (이름 마스킹된 보고서)
   404: 없거나, 본인 결과가 아니거나, 위험분석 결과가 아님 (구분해 알리지 않음)
   ```

   - FastAPI는 `jipge_back` 스키마의 `analysis_results`를 직접 읽지 않는다(공통 규칙: 다른 스키마 직접 읽기·쓰기 금지).
   - 소유권 검증(`member_id` 비교)은 Spring이 한다. FastAPI는 인증된 사용자 ID만 넘긴다.
   - 사용자용 `GET /api/v1/me/risk-analyses/{id}`는 `risk_analyses.id`와 사용자 쿠키 기준이라 Agent 작업자 호출에 쓰지 않는다.
   - 호출 방향은 기존 내부 API와 같이 FastAPI → Spring 한 방향이다.
2. 보고서가 없거나 공개할 수 없으면 동일한 NOT_FOUND로 처리한다.
3. 받은 보고서에서 4절 표에 맞는 부분만 남긴다. 나머지 항목의 이유·근거는 결과에 넣지 않는다.
4. 주소는 시군구와 도로명만 남긴다. 이름은 분석할 때 이미 가린 값이다.
5. 판정과 수치는 저장된 값을 그대로 쓰고 다시 계산하지 않는다(NFR-014).
6. 코드 값의 뜻(`title`, `explanation`, `action`)은 코드가 문장으로 만든다. LLM은 이 문장을 바탕으로 설명한다.
7. 보증금 비율의 기준값(70%·80%)은 보고서의 규칙 버전이 지금과 같을 때만 붙인다.

- 저장된(수정 불가) 결과 조회 예외: Runtime은 버전을 `null`로 전달할 수 있고 Tool은 보고서 생성 당시 `rule_version`·`data_version`을 반환한다.

## 6. ToolResult 출력

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `source_result_id` | `str` | 조회한 기존 `analysis_results.id`. 새 결과 ID가 아니다 |
| `address_masked` | `str\|null` | 시군구와 도로명. 예: `마포구 월드컵로`. 찾지 못하면 `null` |
| `overall_level`, `overall_level_label` | `str` | 전체 등급과 화면 문구 |
| `summary` | `str` | 보고서의 요약 문장, 등급별 항목 이름, 언제 기준인지(등기부 발급일·분석일) |
| `report_created_at` | `datetime` | 분석 시각(한국 시간) |
| `findings` | `list[ReportFinding]` | 고른 항목. 섹션을 비우면 문제가 된 항목 전부. 주소가 다르면 `ADDRESS_MATCH`도 항상 |
| `unchecked_items` | `list[str]` | `UNCHECKED_ITEMS`를 고르거나 섹션을 비웠을 때. 아니면 `[]` |
| `notices` | `list[str]` | 보고서의 고지 문구. 항상 있다 |

`ReportFinding`: `code`, `title`, `level`, `level_label`, `reason_code`, `explanation`(이유 또는 계산식. 등기가 있으면 왜 조심해야 하는지도 적는다), `evidence[]`(`section`, `rank_no`, `registered_at`, `holder_masked`), `action`(권장 확인 조치, 없으면 `null`).

등급 값은 OCR·위험분석 설계서 7.3절의 `NO_SIGNAL`·`CHECK_NEEDED`·`SIGNAL`이고, 항목에는 `UNKNOWN`(확인 불가)이 더 있다.

## 7. Card DTO

새 카드를 만들지 않는다. 답변은 LLM Summary로만 한다.

## 8. LLM Summary

전달: `source_result_id`와 `reason_code`를 뺀 `data` 전체. 이미 질문 관련 항목만 들어 있다.

제외: 질문과 무관한 전체 보고서, 원본 이미지, 주민번호, 상세 주소, 개인 이름, 내부 ID.

## 9. 부족 정보와 reason code

| state 경로 | 조건 | code |
| --- | --- | --- |
| `results.contract.resultId` | 보고서 질문 | `CONTRACT_RESULT_ID_REQUIRED` |

대상 보고서는 그 대화의 결과 카드에서 고른다. 턴 접수 응답의 `state.shownResults`에 `type`이 `RiskReportCard`인 항목이 들어온다.

- 여러 개면 가장 최근 것(목록의 마지막)으로 답하고, 어느 집인지 알 수 있게 `address_masked`를 답변에 함께 적는다.
- 없으면 Tool을 부르지 않고 이 대화에서 분석한 결과가 없다고 안내한다. 위험분석 탭에서 분석한 결과는 대화에 카드가 없어 여기서 찾을 수 없다.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| NOT_FOUND | `CONTRACT_REPORT_NOT_FOUND` | 아니요 | 없거나 본인 보고서가 아님 |
| AUTH | `AUTHENTICATION_REQUIRED` | 아니요 | 로그인 필요 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 1회 | Spring 연결 실패·2초 초과·오류 응답 |
| INTERNAL | `INTERNAL_ERROR` | 아니요 | 저장된 보고서의 형식이 다름 |

함께 실행하는 `contract_search_law`만 실패하면 보고서로 답하고, 관련 법령을 찾지 못했다고 안내한다. 이 Tool이 실패하면 보고서 내용을 답하지 않고 오류 문구를 안내한다.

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
    "address_masked": "마포구 월드컵로",
    "overall_level": "CHECK_NEEDED",
    "overall_level_label": "확인 필요",
    "summary": "위험 신호는 없지만 계약 전에 확인이 필요한 항목이 1건 있어요. 확인이 필요한 항목: 근저당. 위험 신호가 없는 항목: 압류, 신탁. 위험 신호가 없다는 것이 문제가 없다는 보장은 아닙니다. 2026년 12월 30일에 발급한 등기부를 2026년 12월 31일에 분석한 결과입니다. 발급한 뒤에 바뀐 내용은 들어 있지 않으니, 계약 직전에 등기부를 다시 발급받아 확인하세요.",
    "report_created_at": "2026-12-31T14:00:00+09:00",
    "findings": [
      {
        "code": "MORTGAGE",
        "title": "근저당",
        "level": "CHECK_NEEDED",
        "level_label": "확인 필요",
        "reason_code": "CONTRACT_MORTGAGE_EXISTS",
        "explanation": "등기부에 말소되지 않은 근저당 등기가 1건 있습니다. 채권최고액은 모두 240,000,000원입니다. 집이 경매로 넘어가고 근저당의 순위가 보증금보다 앞서면, 보증금을 다 돌려받지 못할 수 있습니다.",
        "evidence": [{"section": "을구", "rank_no": "1", "registered_at": "2021-03-02", "holder_masked": "○○은행"}],
        "action": "채권최고액 기준이라 실제 대출 잔액은 더 적을 수 있습니다. 실제 잔액을 확인하세요. 집주인에게 금융기관의 대출 잔액 증명서를 보여 달라고 요청하세요."
      }
    ],
    "unchecked_items": [],
    "notices": ["AI 답변은 참고용이며 법률·금융 전문 판단을 대신하지 않습니다."]
  }
}
```

- [x] 본인 소유권 검증(Spring)
- [x] 존재·권한 오류 구분 노출 방지
- [x] 질문과 관련된 항목만 반환
- [x] 상세 주소·개인 이름 마스킹
- [x] 수치·판정 원본 일치
- [ ] 질문에 맞는 섹션 고르기(Adapter)
