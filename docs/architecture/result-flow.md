# Tool 결과 전달 흐름 초안

- 작성일: 2026-12-17
- 상태: **초안**
- 담당: 소민
- 관련: D-23·34, REQ-014·046, NFR-014·017·031

> 본문의 단정형 문장은 제안 기준이며, 문서 상태가 `확정`이 되기 전까지는 구현 계약이 아니다.

## 1. 목적

동일한 Tool 실행 결과가 저장·화면·LLM·로그에서 서로 다른 범위로 사용되는 방식을 정의한다.

```text
Domain Tool
  → ToolResult[T]
      ├─ Runtime metadata와 연결
      ├─ Card Adapter → Card DTO → 화면
      ├─ Summary Adapter → LLM Summary → 답변 생성
      └─ Trace Adapter → 최소 실행 로그
```

## 2. 결과별 책임

| 결과 | 목적 | 포함 | 제외 |
| --- | --- | --- | --- |
| ToolResult | 재현·검수·결과 변환 기준 | 도메인 수치·판정·근거·버전 | 원본 파일·비밀정보 |
| Card DTO | 화면 표시 | 사용자에게 필요한 수치·판정·근거 | 내부 점수·검색 score·불필요한 개인정보 |
| LLM Summary | 설명 생성 | 최소 수치·판정·reason code·근거 | 소득·자산 원값·상세 주소·디버그 정보 |
| Trace | 장애 추적·평가 | ID·Tool·상태·시간·오류 코드 | 사용자 원문·보고서 원문·민감정보 |

## 3. 지켜야 할 조건

- Card DTO의 수치·판정은 ToolResult와 일치한다.
- LLM은 ToolResult에 없는 수치·판정을 만들지 않는다.
- 포맷 변경과 단위 변환은 같은 입력이면 항상 같은 결과여야 한다.
- `result_id`는 Runtime 또는 저장 계층이 생성하며 Domain Tool이 만들지 않는다.
- 각 변환은 allowlist를 사용한다.
- 변환 실패 시 원본을 그대로 화면이나 LLM에 전달하지 않는다.

ToolResult는 Domain Tool이 반환하는 공통 실행 결과다. 그중 사용자에게 카드·이력으로 남기는 저장 대상 ToolResult만 회원은 `analysis_results`, 비회원은 Valkey에 보관한다. 조회·근거 조립용 ToolResult와 Tool 호출 전 `NEED_MORE_INFO`는 신규 결과로 저장하지 않는다.

## 4. Card DTO

```json
{
  "type": "PolicyResultCard",
  "schemaVersion": 1,
  "resultId": "res_01JEXAMPLE",
  "props": {},
  "fallbackText": "서울시 청년월세 지원: 추가 확인 필요(소득 정보 없음)"
}
```

`type + schemaVersion`을 카드 registry 키로 사용한다. type 이름은 jipge-docs Agent 인터페이스 명세 v1.0 6.2절을 따르고, `fallbackText`는 Card Adapter가 템플릿으로 만든다(공통 계약 7.1절). 카드 버전(`ui_components.schema_version`)과 저장 결과 버전(`analysis_results.schema_version`)은 별개의 정수이며, 올리는 규칙은 공통 계약 7.1절과 7.4절을 따른다.

## 5. 도메인별 최소화

### 지역추천

- ToolResult: 내부 점수와 데이터 기준 포함 가능
- Card DTO: 상위 추천, 통근, 시세, 추천 근거, 완화 제안
- LLM Summary: 화면에 표시한 추천과 핵심 이유
- 제외: 내부 factor score, 검색·모델 score

### 지원정책

- ToolResult: 조건별 실제 입력과 판정 근거
- Card DTO: 정책 상태, 조건별 결과, 지원 내용, 공고 근거
- LLM Summary: 판정 결과, 필요한 추가 정보, 지원액·기간
- 제외: 소득·자산 원값. 필요한 경우 구간 또는 판정만 전달

### 위험분석

- ToolResult: 권한 검증 후 받은 질문 관련 보고서 구조
- Card DTO: 마스킹한 주소·개인 이름과 결과 요약
- LLM Summary: 질문 관련 항목만 포함
- 제외: 원본 이미지, 주민번호, 전체 보고서 상시 컨텍스트, 상세 주소

개인정보는 답변·선택에 필요하지 않으면 필드 자체를 제외한다. 사용자가 여러 보고서나 대상을 구분해야 하는 경우에만 주소·이름의 일부를 마스킹한 표시값을 사용한다.

## 6. 저장 경계

이 문서는 결과 변환 흐름만 다룬다. 어떤 Tool 결과를 저장하는지, `analysis_results` 컬럼에 무엇을 넣는지는 공통 계약 7.3절(저장 범위)과 7.4절(저장 컬럼 매핑)에 한 번만 정의한다.

요약하면 지역추천·정책 판정·카드로 남길 공고 결과와 위험분석 실행 결과만 저장하고, 보고서 조회·법령 검색처럼 기존 결과를 읽거나 근거를 모으는 실행은 새 `result_id`를 만들지 않는다. 새 저장소는 추가하지 않는다.

## 7. 검수 기준

- [ ] 같은 ToolResult로 항상 같은 Card DTO 생성
- [ ] Card DTO와 원본의 수치·판정 일치
- [ ] LLM Summary 최소 정보 원칙 확인
- [ ] 허용되지 않은 개인정보가 카드·LLM·로그에 없음
- [ ] 알 수 없는 카드 버전의 안전한 기본 표시
- [ ] 답변 수치가 Tool 결과에 포함되는지 검사
