# `housing_recommend_regions` Tool 입출력 명세 초안

> 기존 혜빈 명세를 공통 계약에 맞춰 옮긴 제안이다. 혜빈은 실제 알고리즘과 다르면 Tool 이름·입출력·분리 방식을 수정할 수 있다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | 혜빈 |
| 상태 | 초안 |
| 관련 Agent Task | `RECOMMEND_REGIONS` |
| 관련 REQ·NFR·D | REQ-024~031, D-10·12·25~29·33, NFR-018·035 |
| 회원 전용 | 아니요 |
| 읽기 전용 | 예 |
| 함수 | `async def housing_recommend_regions(req: HousingRecommendRequest) -> ToolResult[HousingRecommendData]` |

하는 일: 서울 법정동 후보 필터·순위·시세·통근·전월세 비교·완화 제안.

하지 않는 일: 공고 검색, 정책 판정, 대출 계산, 사용자 데이터 저장, 답변 문장 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 주소와 현재 조건 정규화 |
| 필수 state | 직장 주소, 최대 통근, 보증금 상한, 거래유형, 월세 선택 시 월세 상한 |
| 권한 검증 | 비회원 사용 가능, 사용량 제한은 Runtime |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | 시세·생활지표·금리·통근 API |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 설명 |
| --- | --- | --- | --- | --- | --- | --- |
| `priorities` | `list[HousingPriority]` | 아니요 | 아니요 | state 유지 | 최대 3개 | 사용자가 이번 요청에서 바꾼 우선순위 |

정렬 비교 플래그는 사용자 의미가 아니므로 LLM 인자에 두지 않는다. 실험군(`WEIGHTED`/`RERANKED`) 선택은 Runtime 설정으로 소민이 관리한다.

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `work_address` | `str` | 예 | 아니요 | - | 서울 주소 | - | SESSION_STATE | 직장 주소 |
| `max_commute_minutes` | `int` | 예 | 아니요 | - | 10~120 | 분 | SESSION_STATE | 최대 통근 |
| `max_deposit_krw` | `int` | 예 | 아니요 | - | 0 이상 | 원 | SESSION_STATE | 보증금 상한 |
| `max_monthly_rent_krw` | `int` | 조건부 | 예 | `null` | 0 이상 | 원 | SESSION_STATE | 월세 선택 시 필수, 관리비 제외 |
| `rent_types` | `list[RentType]` | 예 | 아니요 | - | `JEONSE`, `MONTHLY` | - | SESSION_STATE | 1개 이상 |
| `priorities` | `list[HousingPriority]` | 아니요 | 아니요 | 도메인 기본값 | 5종 중 최대 3개 | - | `[LLM_ARGUMENT, SESSION_STATE]` | 순서가 우선순위 |
| `building_types` | `list[BuildingType]` | 아니요 | 아니요 | 전체 | 4종 | - | SESSION_STATE | 주택 유형 |
| `area_band` | `AreaBand` | 아니요 | 아니요 | 40㎡ 이하 | `[담당자 확인 필요]` | ㎡ | SESSION_STATE | 전용면적 구간 |
| `ranking_method` | `RankingMethod` | 예 | 아니요 | - | `WEIGHTED`, `RERANKED` | - | SERVER_CONTEXT | 실험·채택 설정 |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 기준일·데이터 버전 |

관리비는 입력 state에 있어도 추천 필터에는 사용하지 않는다.

## 5. 처리 규칙과 버전

1. 주소를 좌표로 변환한다.
2. 예산·유형·면적으로 법정동 후보를 필터링한다.
3. 상위 후보의 통근 시간을 계산하고 캐시한다.
4. 통근·안전·편의시설·공원·비용 점수를 계산한다.
5. 규칙 기반 또는 실험 설정에 따른 재정렬을 적용한다.
6. 상위 5개와 전세·월세 비교를 만든다.
7. 결과가 없으면 완화 제안을 최대 3개 계산한다.

우선순위·주택유형·면적 기본값은 결과에 영향을 주므로 `assumptions`에 실제 적용값과 reason code를 기록한다.

- `rule_version`: 가중치·전월세 비교 규칙 버전
- `data_version`: 시세·지표 snapshot 버전
- 기준일: `execution_context.evaluation_date`

## 6. ToolResult 출력

| `data` 필드 | 타입 | 필수 | 단위·enum | 설명 |
| --- | --- | --- | --- | --- |
| `method` | `RankingMethod` | 예 | `WEIGHTED/RERANKED` | 실제 적용 방식 |
| `candidate_count` | `int` | 예 | 개 | 필터 통과 수 |
| `applied_weights` | `dict[HousingPriority, Decimal]` | 예 | ratio | 실제 가중치 |
| `missing_factors` | `list[HousingPriority]` | 예 | enum | 데이터 부족 요소 |
| `regions` | `list[RegionRecommendation]` | 예 | 최대 5개 | 순위순 추천 |
| `relax_suggestions` | `list[RelaxSuggestion]` | 예 | 최대 3개 | 결과 없음 시 제안 |

`RegionRecommendation`은 `rank`, `bjd_code`, `sigungu_code`, 표시명, 내부 점수, `commute_minutes`, 거래유형별 시세, 시세 기준·표본 수·추정 범위, `type_advice`, 키워드·reason code를 포함한다.

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| 카드 type | `RegionRecommendationCard`. 결과 없음일 때 조건 완화 제안도 같은 카드의 `props`에 넣는다(제안 버튼은 `conditions.update`로 제출) |
| schema version | `1` (초안) |
| 제외 | 내부 total/factor score, 검색 score |
| 마스킹 | 사용자 주소 원문은 카드에 포함하지 않음 |
| fallbackText | `[담당자 확인 필요]` 카드 한두 문장 요약 템플릿(500자 이내, LLM 미사용) |

ToolResult의 추천 순위·시세·통근·판정·근거를 값 변경 없이 매핑한다.

## 8. LLM Summary

전달: 동 이름, 순위, 통근, 시세, 관리비 미포함 표시, 전월세 조언, 추천 reason code, 완화 제안.

제외: 내부 점수, 가중치 상세, 사용자 직장 상세 주소, 캐시 키, 외부 API 원문.

## 9. 부족 정보와 reason code

| state 경로 | 조건 | reason code |
| --- | --- | --- |
| `conditions.work.address` | 항상 | `HOUSING_WORK_ADDRESS_REQUIRED` |
| `conditions.commute.maxMinutes` | 항상 | `HOUSING_COMMUTE_REQUIRED` |
| `conditions.budget.depositMaxKrw` | 항상 | `HOUSING_DEPOSIT_REQUIRED` |
| `conditions.budget.monthlyRentMaxKrw` | 월세 선택 | `HOUSING_MONTHLY_RENT_REQUIRED` |

전월세 reason code: `ONLY_JEONSE_FITS`, `ONLY_MONTHLY_FITS`, `MARKET_JEONSE`, `MARKET_MONTHLY`, `SIMILAR`.

## 10. 오류와 실행 정책

| kind | code | retryable | 발생 조건 |
| --- | --- | --- | --- |
| INPUT | `HOUSING_ADDRESS_NOT_FOUND` | 아니요 | 주소 해석 실패 |
| INPUT | `HOUSING_ADDRESS_OUT_OF_RANGE` | 아니요 | 지원 범위 밖 |
| INPUT | `HOUSING_INVALID_CONDITION` | 아니요 | 범위·조합 오류 |
| TRANSIENT | `EXTERNAL_API_ERROR` | 예, 1회 | 통근·외부 데이터 실패 |
| TRANSIENT | `TIMEOUT` | 예, 1회 | 제한 시간 초과 |

Tool은 읽기 전용이며 같은 입력·버전 재호출에 안전해야 한다.

## 11. 개인정보와 로그

| 위치 | 포함 | 제외 |
| --- | --- | --- |
| Request | 추천에 필요한 조건 | 프로필 전체·user_id |
| ToolResult | 추천 계산 결과 | 외부 원문·비밀정보 |
| Card | 표시용 추천 결과 | 내부 점수·직장 상세 주소 |
| LLM | 카드 설명용 최소 정보 | 내부 점수·원본 주소 |
| log | request/result ID, 상태, 시간 | 주소·예산 원값·사용자 문장 |

## 12. 예시와 검수 기준

아래 JSON은 `data` 필드 검토를 위한 간단 예시다. 실제 ToolResult는 공통 계약 6절의 전체 응답 형식을 사용한다.

```json
{
  "status": "OK",
  "data": {
    "method": "WEIGHTED",
    "candidate_count": 38,
    "regions": [{"rank": 1, "bjd_code": "1123010700", "sigungu_code": "11230", "commute_minutes": 31}],
    "relax_suggestions": []
  }
}
```

- [ ] 원 단위 변환과 경계값
- [ ] 선호 조건 5종만 사용
- [ ] 관리비 필터 제외
- [ ] DONG/GU 추정과 표본 수
- [ ] 전월세 ±0.5%p 경계
- [ ] LLM 재정렬이 후보·수치를 변경하지 않음
- [ ] `NO_RESULT`와 완화 제안
- [ ] `[담당자 확인 필요]` 면적 코드·금리·통근 캐시·평가 지표
