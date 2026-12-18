# 지원정책 도메인 설계 초안

- 작성일: 2026-12-17 (수정 2026-12-18)
- 상태: **초안** (월세 지원 2개 정책 확정 제안)
- 담당: 용현
- 관련: REQ-028·033~038, D-30~33, NFR-005·018

> 기존 지원정책 명세와 v2.1 문서를 기준으로 소민이 옮긴 초안이다. 정책 범위·필드·근거 매핑이 실제 구현과 다르면 용현이 수정할 수 있다.

## 1. 책임

- 사용자·주거 조건으로 정책 자격을 규칙 기반 판정한다.
- 조건별 PASS/FAIL/UNKNOWN과 reason code를 제공한다.
- 규칙 버전에 고정 연결된 공고 근거를 제공한다.
- 정책별 부족 정보를 구조화한다.
- 월세 지원 정책의 지원 전후 주거비를 계산한다.
- 지역별 공공임대 공고를 조회한다.
- 공고 자유 질문에 필요한 원문 문단을 검색한다.

## 2. 하지 않는 일

- 최종 수급 자격 확정
- 규칙에 없는 조건의 추측 판정
- RAG 검색 결과로 자격 판정
- 사용자 답변 문장 생성
- 사용자 프로필·state 직접 저장

## 3. P0 정책 범위

| ID | 정책 | 상태 |
| --- | --- | --- |
| `MOLIT_YOUTH_MONTHLY_RENT` | 국토부 청년월세 지원 | 확정 제안(2026-12-18, 용현). 규칙은 정책 판정 설계서 v1.0 |
| `SEOUL_YOUTH_MONTHLY_RENT` | 서울시 청년월세 지원 | 확정 제안(2026-12-18, 용현). 규칙은 정책 판정 설계서 v1.0 |
| `SH_YOUTH_PURCHASE_RENTAL` | SH 청년 매입임대 | M1 이후. 회차별 모집공고라 공고 수집 방식(ai #52)을 먼저 정한다 |
| `YOUTH_SAFE_HOUSING` | 청년안심주택 | M1 이후. 위와 같음 |

행복주택, 중개보수·이사비 지원, 장기안심주택은 P1이다.

- 판정 조건·기준값·근거 쪽수: jipge-docs [정책 판정 설계서 v1.0](https://github.com/team-soragae/jipge-docs/blob/main/design/집게-정책-판정-설계서-v1.0.md)
- 입력·출력 형식: [`policy_judge_eligibility` 명세 v0.2](../tools/policy_judge_eligibility.md)

## 4. 판정 규칙

조건별 결과:

```text
PASS
FAIL
UNKNOWN
```

정책 상태 집계:

- FAIL이 하나라도 있으면 `INELIGIBLE`
- FAIL 없이 UNKNOWN이 있으면 `NEED_MORE_INFO`
- 모두 PASS이면 `ELIGIBLE`
- 규칙을 지원하지 않으면 `NOT_SUPPORTED`

동일한 규칙 버전은 동일한 근거 문단·공고명·페이지·조항을 반환해야 한다.

## 5. 근거와 RAG 분리

| 목적 | 방식 |
| --- | --- |
| 자격 판정 근거 | 규칙 버전에 고정 매핑된 근거 |
| 공고 자유 질문 | `policy_search_notices` RAG 원문 문단 |

자격 판정의 재현성을 위해 RAG 검색 결과를 판정 근거로 사용하지 않는다. 자유 질문은 검색된 원문과 출처 범위에서만 답한다.

## 6. 주거비 비교

`policy_judge_eligibility` 결과에 포함한다.

```text
지원 전 = 월세 + 관리비
지원 후 = max(0, 월세 - 적용 가능한 월 지원액) + 관리비
```

- 국토부·서울시 월세 지원만 비교한다.
- 충족 판정일 때 적용한다.
- 정보가 부족하면 계산하지 않고 필요한 필드를 반환한다.
- 공공임대와 대출 이자는 비교하지 않는다.
- 자격 판정이지 실제 수급 확정이 아니라는 안내를 제공한다.

## 7. Tool

| Tool | 책임 | 상태 |
| --- | --- | --- |
| `policy_judge_eligibility` | 규칙 판정·고정 근거·What-if·주거비 비교 | 초안 |
| `policy_search_notices` | 공고 목록 조회·공고문 원문 문단 검색 | 초안 |

정책 Tool 2개 구성은 D-33의 결정이다. 각 Tool의 내부 operation이나 입력 구조는 용현이 변경할 수 있다.

## 8. 개인정보

- 소득·자산 원값은 규칙 엔진에서만 사용한다.
- LLM Summary에는 판정 결과·필요한 구간·부족 필드만 전달한다.
- 프로필에 없는 추가 정보는 사용자에게 묻되 자동 저장하지 않는다.

## 9. 담당자 확인 필요

월세 지원 2개 정책 기준으로 2026-12-18에 채웠다(용현). SH·안심주택은 M1 이후 다시 확인한다.

- [x] P0 정책 ID와 정책별 rule version 형식: 3절, 명세 v0.2 5절(`policy-rules-2026.1`)
- [x] 기존 5개 정책에서 제거·추가되는 입력 필드: 명세 v0.2 4절
- [x] 부모 소득·재산·군 복무·수급 상태의 state 경로: 명세 v0.2 4절(`conditions.originHousehold.*`, `conditions.person.militaryServiceMonths`, `conditions.benefit.*`). 공통 계약 5.3절·상태 설계서 3절 반영은 소민에게 요청
- [x] 정책별 reason code와 근거 매핑 구조: 명세 v0.2 6.2·9절
- [x] 중복 수혜 규칙과 주거비 비교 적용 순서: 중복 수혜는 조건 `DUPLICATE_BENEFIT`으로 상태 집계에 포함하고, 주거비 비교는 `ELIGIBLE`일 때만 만든다(명세 v0.2 5절)
- [x] 탭 실행 `compare_housing_cost`: `policy_judge_eligibility`의 주거비 계산을 재사용하는 탭 진입점(공통 계약 7.3절)
- [ ] SH 청년 매입임대·청년안심주택 판정 조건(M1 이후)
- [ ] `policy_search_notices`의 operation 구성(`LIST_NOTICES`·`SEARCH_PASSAGES`)과 입력 구조
- [ ] 검색 top-k와 Recall@5 평가 데이터셋
