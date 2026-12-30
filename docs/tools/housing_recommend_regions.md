# `housing_recommend_regions` Tool 입출력 명세 v0.6

> v0.1은 소민이 기존 혜빈 명세를 공통 계약에 맞춰 옮긴 초안이다. v0.2는 혜빈이 지역추천 설계서 v1.0에서 정한 면적 입력·통근 계산·전세·월세 비교·완화 제안·카드 문구를 반영했다. v0.3은 구현(ai #41)에 맞춰 직장 위치를 주소 대신 지하철역·구·동으로 받도록 바꾸고(외부 API 없음), 결과에 통근 기준(`work_location`)과 오류 코드를 정리했다. v0.4는 전세·월세 추천(ai #42)을 채웠다. v0.5는 조건을 바꿔 다시 추천할 때의 규칙(ai #43)을 적었다. v0.6은 카드 필드와 완화 제안 문장을 구현(ai #70)에 맞췄다.
>
> 후보 필터, 통근 시간, 점수·가중치, 전세·월세 추천, 완화 제안의 규칙과 이유는 jipge-docs [지역추천 설계서 v1.0](https://github.com/team-soragae/jipge-docs/blob/main/design/집게-지역추천-설계서-v1.0.md)에 있다. 이 문서는 Tool이 주고받는 형식만 정한다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | 혜빈 |
| 상태 | v0.5 (ai #41·#42·#43 반영) |
| 관련 Agent Task | `RECOMMEND_REGIONS` |
| 관련 REQ·NFR·D | REQ-024~031, D-10·12·25~29·33, NFR-018·035 |
| 회원 전용 | 아니요 |
| 읽기 전용 | 예 |
| 함수 | `async def housing_recommend_regions(req: HousingRecommendRequest) -> ToolResult[HousingRecommendData]` (`app/domains/housing/tools.py`, 계산은 `service.recommend_regions`) |

하는 일: 서울 법정동 후보 필터·통근 시간·순위·대표 시세·전세·월세 추천·결과 없음 완화 제안.

하지 않는 일: 공고 검색, 정책 판정, 대출 계산, 관리비 반영, 사용자 데이터 저장, 답변 문장 생성.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | 현재 조건 정규화. 직장 위치는 사용자가 말한 역·구·동 이름을 그대로 넘긴다 |
| 필수 state | 직장 위치, 최대 통근, 보증금 상한, 거래유형, 월세 선택 시 월세 상한 |
| 권한 검증 | 비회원 사용 가능, 사용량 제한은 Runtime |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | `region_dongs`(동·생활 점수), `market_price_stats`(시세), `base_rates`(정기예금 금리), 대중교통 데이터(`transit_*`), 직장 위치용 지하철역·행정동 이름(`transit_stops`, `region_dongs.adm_names`), 통근 캐시(Valkey). 직장 위치 찾기와 통근 계산에 외부 API(지오코딩·길찾기)는 쓰지 않는다 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 설명 |
| --- | --- | --- | --- | --- | --- | --- |
| `priorities` | `list[HousingPriority]` | 아니요 | 아니요 | state 유지 | 최대 3개 | 사용자가 이번 요청에서 바꾼 우선순위 |

정렬 비교 플래그는 사용자 의미가 아니므로 LLM 인자에 두지 않는다. 실험군(`WEIGHTED`/`RERANKED`) 선택은 Runtime 설정으로 소민이 관리한다.

## 4. Tool 입력

| 필드 | 타입 | 필수 | nullable | 기본값 | 범위·enum | 단위 | 출처 | 설명 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `work_address` | `str` | 예 | 아니요 | - | 1~100자 | - | SESSION_STATE (`conditions.work.address`) | 직장 위치. 서울 지하철역(예: `강남역`) 또는 동 이름(예: `역삼동`, `강남구 역삼동`, 행정동 `역삼1동`도 됨). 구만으로는 찾지 못한다. 상세 주소·버스 정류장 이름은 받지 않는다. 필드 이름은 state와 맞추려고 그대로 둔다 |
| `max_commute_minutes` | `int` | 예 | 아니요 | - | 10~120 | 분 | SESSION_STATE | 최대 통근 |
| `max_deposit_krw` | `int` | 예 | 아니요 | - | 0 이상 | 원 | SESSION_STATE | 보증금 상한 |
| `max_monthly_rent_krw` | `int` | 조건부 | 예 | `null` | 0 이상 | 원 | SESSION_STATE | 월세 선택 시 필수, 관리비 제외 |
| `rent_types` | `list[RentType]` | 예 | 아니요 | - | `JEONSE`, `MONTHLY` | - | SESSION_STATE | 1개 이상 (`conditions.housing.rentTypes`) |
| `priorities` | `list[HousingPriority]` | 아니요 | 아니요 | `[COMMUTE, COST]` | 5종 중 최대 3개 | - | `[LLM_ARGUMENT, SESSION_STATE]` | 순서가 우선순위 |
| `building_types` | `list[BuildingType]` | 아니요 | 아니요 | 4종 전체 | `APT`, `ROW_HOUSE`, `OFFICETEL`, `DETACHED` | - | SESSION_STATE | 주택 유형 |
| `area_bands` | `list[AreaBand]` | 아니요 | 아니요 | `[UNDER_20, A20_40]` | `UNDER_20`, `A20_40`, `A40_60`, `OVER_60` | ㎡ | SESSION_STATE | 전용면적 구간, 여러 개 선택 가능 (`conditions.housing.areaBands`) |
| `ranking_method` | `RankingMethod` | 예 | 아니요 | - | `WEIGHTED`, `RERANKED` | - | SERVER_CONTEXT | 실험·채택 설정. 지금은 `WEIGHTED`만 지원하고 `RERANKED`는 `BAD_REQUEST`(REQ-031에서 붙인다) |
| `execution_context` | 공통 모델 | 예 | 아니요 | - | 공통 계약 | - | SERVER_CONTEXT | 기준일·데이터 버전 |

- 면적 구간: `UNDER_20` 20㎡ 이하, `A20_40` 20~40㎡, `A40_60` 40~60㎡, `OVER_60` 60㎡ 초과 (설계서 4.1·4.2).
- 관리비는 입력 state에 있어도 추천 필터에는 사용하지 않는다.
- `rent_types`·`priorities`·`building_types`·`area_bands`에 같은 값이 두 번 있거나, `MONTHLY`를 골랐는데 `max_monthly_rent_krw`가 없으면 입력 검증에서 막는다.

### 4.1 직장 위치 찾기 (ai #41, 2026-12-27 결정)

입력을 띄어쓰기로 나눈 낱말마다 아래 순서로 본다. 우리 DB만 쓴다.

1. `서울`, `서울시`, `서울특별시`는 넘어간다.
2. 서울 밖 지역 이름(17개 시·도, 경기·인천 주요 시, `판교`·`분당`·`일산`. `판교역`처럼 끝의 "역"을 뗀 이름도 본다)이 있으면 `HOUSING_ADDRESS_OUT_OF_RANGE`.
3. 구 이름이 있으면 기억해 두고 동은 그 구 안에서만 찾는다.
4. 구가 없으면 지하철역 → 동, 구가 있으면 동 → 지하철역 순서로 찾는다. 역과 동 이름이 같은 곳(목동·창동 등)에서 구를 붙여 말하면 동네를 뜻한다고 본다.
   - 지하철역: `강남역`, `강남` 모두 찾는다. 환승역은 노선별 위치의 평균에서 출발한다.
   - 동: 법정동 이름 → 없으면 행정동 이름(`region_dongs.adm_names`). 같은 이름의 법정동이 여러 구에 있으면(신사동, 신정동) `HOUSING_ADDRESS_AMBIGUOUS`와 후보(`detail.candidates`)를 돌려준다. 후보에는 같은 이름의 행정동이 있는 구도 넣는다(예: `["강남구 신사동", "관악구 신사동", "은평구 신사동"]`). 법정동이 하나뿐이면 그 동으로 본다(`삼성동` → 강남구. 관악구 행정동 삼성동은 `관악구 삼성동`으로 말한다). 법정동 없이 행정동 이름만 여러 구에 있어도 후보를 돌려준다. Agent는 후보를 보여 주고 구를 붙여 다시 부른다.
   - 법정동이면 동 중심, 행정동이 법정동 하나에 걸치면 그 동 중심, 여러 개에 걸치면 그 법정동 중심들의 가운데에서 출발한다.
5. 못 찾으면 `HOUSING_ADDRESS_NOT_FOUND`("서울 지하철역이나 동 이름(예: 강남역, 역삼동)으로 알려 주세요"). 구만 말한 경우, 버스 정류장 이름(이름이 많이 겹친다), 목록에 없는 서울 밖 지명도 여기로 온다.

찾은 위치는 결과 `work_location`에 이름표(`강남역`, `강남구 역삼동`)로 남겨 카드에 "강남역 기준"처럼 보여 준다.

## 5. 처리 규칙과 버전

1. 직장 위치를 좌표로 바꾼다(4.1).
2. 최근 2년 신규 전월세 거래가 0건인 동(`region_dongs.is_active = false`)을 뺀다 (설계서 3).
3. 예산 필터: 고른 주택 유형 × 면적 구간 × 거래 유형 조합 중 **하나라도** 시세 중앙값이 상한 이하면 통과한다. 월세는 보증금·월세 둘 다 상한 이하여야 한다 (설계서 5.1).
4. 통근 시간을 계산하고 최대 통근을 넘는 동을 뺀다. 서울 법정동 467개 전부 같은 방식(지하철 + 걷기, 이후 버스 추가)으로 계산하고, 필터·점수·카드에 같은 값 하나를 쓴다 (설계서 4.4).
5. 통근·비용·안전·편의시설·공원을 후보 안 백분위(0~100)로 바꾼다. 비용은 월 환산 주거비(월세 + 보증금 × 정기예금 금리 ÷ 12)다 (설계서 5.2).
6. 가중합으로 순위를 매긴다. 가중치는 순위합(3개 50/33/17, 2개 67/33, 1개 100), 고르지 않은 요소는 0이다. 동점은 1순위 → 2순위 → 3순위 요소 점수 → 법정동 코드 순 (설계서 5.3·5.4). 실험 설정이 `RERANKED`면 LLM이 순서만 바꾼다.
7. 상위 5개에 대표 시세, 전세·월세 추천, 강점을 붙인다 (설계서 5.5·6).
8. 후보가 0개면 완화 제안을 최대 3개 계산한다 (설계서 5.6).

통근 캐시: Valkey에 (동 중심점, 직장 좌표 500m 격자) 키로 30일 보관한다 (설계서 4.4).

우선순위·주택유형·면적 기본값은 결과에 영향을 주므로 `assumptions`에 실제 적용값과 reason code를 기록한다.

| 기본값 | reason code |
| --- | --- |
| 우선순위 `[COMMUTE, COST]` | `HOUSING_DEFAULT_PRIORITIES` |
| 면적 `[UNDER_20, A20_40]` | `HOUSING_DEFAULT_AREA_BANDS` |
| 주택 유형 4종 전체 | `HOUSING_DEFAULT_BUILDING_TYPES` |

M1 목업(`app/tools/mocks/housing_recommend_regions.json`)의 기본 우선순위(통근·비용·공원)는 실제 Tool을 붙일 때 위 값으로 바꾼다.

- `rule_version`: 가중치·전월세 비교 규칙 버전
- `data_version`: 시세·지표 snapshot 버전
- 기준일: `execution_context.evaluation_date`

### 5.1 조건 바꿔 다시 추천 (ai #43, 2026-12-28)

사용자가 "통근 50분으로 다시", "보증금 1억까지"처럼 조건을 바꾸거나 완화 제안 버튼을 누르면 Tool을 다시 부른다.

| 단계 | 담당 | 내용 |
| --- | --- | --- |
| 1. 바뀐 조건 반영 | Runtime(소민) | `conditions.update`로 state에 병합한다. 보낸 필드만 바꾸고, `null`이면 지운다. 바꾸지 않은 조건은 그대로 둔다 |
| 2. Tool 입력 만들기 | Runtime(소민) | 병합한 state **전체**로 `HousingRecommendRequest`를 다시 만든다(3절·4절). 다른 Tool과 같은 방식으로 맞춘다 |
| 3. 다시 계산 | Tool(혜빈) | 받은 조건 전체로 처음부터 계산한다(5절 1~8). 이전 호출 결과를 기억하지 않는다 |

- **Tool은 상태를 갖지 않는다.** 같은 조건·같은 데이터·같은 규칙이면 몇 번을 불러도 같은 결과다. 이전 호출과 섞이지 않는다.
- 바뀐 부분만 다시 계산하지 않는 이유: 점수가 **남은 후보 안의 백분위**라서 조건 하나가 바뀌어 후보가 달라지면 모든 동의 점수와 순위가 같이 바뀐다. 일부만 고치면 처음부터 계산한 결과와 달라질 수 있다.
- 다시 계산해도 느려지지 않는 이유: 가장 오래 걸리는 통근 계산은 직장 위치가 같으면 통근 캐시(5절)를 그대로 쓴다. 예산·면적·유형·우선순위만 바꾸면 DB 조회와 순위 계산만 다시 한다.
- 완화 제안(6.2)의 `path`는 state 경로와 같고 `value`는 바꾼 뒤의 전체 값이다. 제안 버튼이 `path`·`value`로 `conditions.update` payload를 만들어 보내고 Tool을 다시 부르면, 결과의 `candidate_count`가 제안의 `region_count`와 같다(같은 데이터·규칙일 때).
- 확인한 테스트
  - `tests/domains/housing/test_ranking.py`: `test_commute_area_building_suggestions_match_rerun`, `test_rent_and_deposit_suggestions_match_rerun` (제안 5종을 적용해 다시 계산하면 `region_count`와 같음)
  - `tests/domains/housing/test_service.py`: `test_same_conditions_give_same_result`, `test_tool_does_not_remember_previous_call`
  - 실제 데이터(12/27, 로컬 DB): 결과 없음 조건에서 나온 제안 5개를 적용해 다시 부르니 모두 `region_count`와 같았다

## 6. ToolResult 출력

| `data` 필드 | 타입 | 필수 | 단위·enum | 설명 |
| --- | --- | --- | --- | --- |
| `method` | `RankingMethod` | 예 | `WEIGHTED/RERANKED` | 실제 적용 방식 |
| `candidate_count` | `int` | 예 | 개 | 예산·통근 필터 통과 수 |
| `applied_weights` | `dict[HousingPriority, Decimal]` | 예 | ratio | 실제 가중치 |
| `missing_factors` | `list[HousingPriority]` | 예 | enum | 데이터 부족 요소 |
| `work_location` | `WorkLocation` | 예 | - | 통근 계산 기준. `kind`(`STATION` 역 위치 / `DONG` 동 중심), `label`(예: `강남역`, `강남구 역삼동`). 사용자가 말한 원문이 아니라 찾은 역·동 이름이다 |
| `regions` | `list[RegionRecommendation]` | 예 | 최대 5개 | 순위순 추천 |
| `relax_suggestions` | `list[RelaxSuggestion]` | 예 | 최대 3개 | 결과 없음일 때만. 그 밖에는 `[]` |

### 6.1 `RegionRecommendation`

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `rank` | `int` | 1~5 |
| `bjd_code` | `str` | 법정동 코드 10자리 |
| `sigungu_code` | `str` | 구 코드 5자리. 공고 연결에 쓴다 |
| `sigungu_name`, `dong_name` | `str` | 표시명 |
| `commute_minutes` | `int` | 예상 통근 시간(분) |
| `market_prices` | `list[MarketPrice]` | 거래 유형마다 대표 조합 1개. 거래 유형을 하나만 골랐으면 그 유형만 |
| `type_advice` | `TypeAdvice` | 전세·월세 추천 |
| `strength_factors` | `list[HousingPriority]` | 사용자가 고른 요소 중 후보 안 백분위 50 이상, 높은 순 최대 2개 (설계서 5.5) |

`applied_weights` 값은 소수 넷째 자리로 반올림한다(예: 3개면 0.5000/0.3333/0.1667).

내부 점수(총점·요소별 백분위)는 ToolResult에 넣지 않는다(2026-12-24 혜빈 결정).

`MarketPrice`: 대표 조합은 동 시세 우선 → 거래 수 많은 것 → 더 싼 것 순으로 고른다 (설계서 5.5). 전세·월세를 둘 다 골랐고 같은 유형·면적 조합이 둘 다 예산을 통과하면 그 조합을 쓴다 (설계서 6).

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `rent_type` | `RentType` | `JEONSE`, `MONTHLY` |
| `building_type` | `BuildingType` | 대표 조합의 주택 유형 |
| `area_band` | `AreaBand` | 대표 조합의 면적 구간 |
| `deposit_krw` | `int` | 보증금 중앙값(원) |
| `monthly_rent_krw` | `int \| null` | 월세 중앙값(원). 전세면 `null` |
| `price_basis` | enum | `DONG`(동 거래 5건 이상), `GU`(구 추정) |
| `sample_count` | `int` | 계산에 쓴 거래 수 |
| `estimate_range` | `EstimateRange \| null` | `GU`일 때만 보증금·월세 25~75 백분위 |

`TypeAdvice` (ai #42):

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `recommended_type` | `RentType \| null` | 비슷함·비교할 수 없음이면 `null` |
| `reason_code` | `str \| null` | 9절. 거래 유형을 하나만 골랐으면 `null` |
| `conversion_rate` | `Decimal \| null` | 전환율(%), 소수 둘째 자리 반올림. 비교했을 때만(`MARKET_*`, `SIMILAR`) |
| `base_rate` | `Decimal \| null` | 비교에 쓴 정기예금 금리(%). 비교했을 때만 |
| `base_month` | `str \| null` | 금리 기준 월 `YYYY-MM` (REQ-025). 비교했을 때만 |

전세·월세 비교: 전환율(%) = 월세 × 12 ÷ (전세 보증금 − 월세 보증금) × 100. 한국은행 예금은행 정기예금(신규취급액) 금리의 `base_rates` 최신 월 값과 비교해 +0.5%p 초과면 전세 유리, −0.5%p 미만이면 월세 유리, ±0.5%p 이내(경계 포함)면 비슷함이다. 같은 유형·면적 조합이 없거나 월세 보증금이 전세 보증금 이상이면 계산하지 않는다 (설계서 6). 비교 경계는 반올림 전 값으로 판단한다. 같은 조합이 여러 개면 구 추정 줄이 적은 것 → 두 줄 거래 수 합이 많은 것 → 둘 중 낮은 월 환산 주거비가 싼 것 순으로 하나를 고른다.

### 6.2 `RelaxSuggestion`

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `path` | `str` | 바꿀 state 경로 (아래 표) |
| `value` | JSON 값 | 바꿀 값. 제안 버튼이 `path`와 함께 `conditions.update` payload로 만든다 |
| `region_count` | `int` | 이 값으로 바꾸면 추천되는 동 수 (1 이상) |

| 조건 | `path` | 한 단계 | 최대 |
| --- | --- | --- | --- |
| 최대 통근 | `conditions.commute.maxMinutes` | +10분 | 120분 |
| 면적 | `conditions.housing.areaBands` | 바로 옆 구간 1개 추가 | 1단계 |
| 주택 유형 | `conditions.housing.buildingTypes` | 고르지 않은 유형 모두 추가 | 1단계 |
| 월세 상한 | `conditions.budget.monthlyRentMaxKrw` | +5만원 | 원래 상한의 +50% |
| 보증금 상한 | `conditions.budget.depositMaxKrw` | +1,000만원 | 원래 상한의 +50% |

- 한 번에 조건 하나만 바꾸고, 처음으로 1곳 이상 나오는 값에서 멈춘다. 최대까지 가도 0곳이면 그 조건은 제안하지 않는다.
- 통근 → 면적 → 주택 유형 → 월세 → 보증금 순으로 최대 3개. 거래 유형은 바꾸지 않는다.
- 목록·금액 값은 state 형식 그대로 보낸다(면적·유형은 추가한 뒤의 전체 목록, 금액은 원).

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| 카드 type | `RegionRecommendationCard`. 결과 없음일 때 조건 완화 제안도 같은 카드의 `props`에 넣는다(제안 버튼은 `conditions.update`로 제출) |
| schema version | `1` (초안) |
| 제외 | 내부 total/factor score, 검색 score, 가중치 상세 |
| 마스킹 | 사용자가 말한 직장 위치 원문은 카드에 포함하지 않음. 찾은 역·동 이름표(`work_location.label`)만 쓴다 |
| fallbackText | 아래 템플릿(500자 이내, LLM 미사용) |

ToolResult의 추천 순위·시세·통근·판정·근거를 값 변경 없이 매핑한다.

`props` 필드(camelCase, Card Adapter `app/agent/cards.py`):

| 필드 | 원본 |
| --- | --- |
| `regions[]` | `rank`, `bjdCode`, `sigunguCode`, `sigunguName`, `dongName`, `commuteMinutes`, `marketPrices[]`(`rentType`, `depositKrw`, `monthlyRentKrw`, `priceBasis`, `sampleCount`, `estimateRange`), `typeAdvice`(`recommendedType`, `reasonCode`, `conversionRate`, `baseRate`, `baseMonth`), `strengthFactors` |
| `relaxSuggestions[]` | `path`, `value`, `regionCount`. 결과 없음일 때만 있다. 버튼은 `path`·`value`로 `conditions.update` payload를 만들어 보낸다 |
| `workLocation` | `work_location`의 `kind`, `label` ("강남역 기준" 표시용) |
| `evaluationDate` | `basis.evaluation_date` |

`method`, `candidate_count`, `applied_weights`, `missing_factors`는 카드에 넣지 않는다.

제안 버튼의 payload는 `path`에서 앞의 `conditions.`를 뺀 경로를 중첩 객체로 만든다(Agent 인터페이스 명세 3.2). 예: `path` `conditions.commute.maxMinutes`, `value` `50` → `{ "commute": { "maxMinutes": 50 } }`

`fallbackText` 템플릿:

| 경우 | 템플릿 |
| --- | --- |
| 결과 있음 | `추천 동네 {n}곳: 1. {구} {동}(예상 통근 {분}분[, 강점 {강점 라벨}][, {전월세 라벨}]) / 2. …` (최대 5개) |
| 결과 없음, 제안 있음 | `조건에 맞는 동네가 없어요. 바꿔 볼 조건: {조건 문장} {n}곳 / …` |
| 결과 없음, 제안 없음 | `조건에 맞는 동네를 찾지 못했어요. 예산이나 통근 조건을 바꿔 다시 찾아 주세요.` |

- `[ ]` 부분은 값이 없으면 뺀다. 강점이 없으면 강점을, 거래 유형을 하나만 골랐거나 `NOT_COMPARABLE`이면 전월세 라벨을 뺀다.
- 강점 라벨: `COMMUTE` 통근, `COST` 비용, `SAFETY` 안전, `CONVENIENCE` 편의시설, `PARK` 공원. 2개면 `·`로 잇는다.
- 전월세 라벨: `MARKET_JEONSE` 전세 유리, `MARKET_MONTHLY` 월세 유리, `SIMILAR` 전월세 비슷, `ONLY_JEONSE_FITS` 전세만 예산 내, `ONLY_MONTHLY_FITS` 월세만 예산 내.
- 조건 문장: `최대 통근 50분이면`, `면적을 20㎡ 이하·20~40㎡·40~60㎡로 넓히면`, `주택 유형을 전체로 넓히면`, `월세 상한 55만원이면`, `보증금 상한 1억 1,000만원이면`. 면적·유형 제안의 `value`는 바꾼 뒤의 전체 목록이라 추가한 값만 따로 쓰지 않고 전체 목록으로 적는다. 만원 단위가 아닌 금액은 `333,333원`처럼 원 그대로 쓴다.
- 사용자 주소와 예산 원값은 넣지 않는다(공통 계약 7.1).
- `[담당자 확인 필요]` 카드의 통근 시간을 "예상"으로 표시할지 범위로 표시할지(용현, 프론트 작업 때 결정, 설계서 4.4 ②). 범위로 정하면 템플릿의 `예상 통근 {분}분`도 같이 바꾼다.

예시:

```text
추천 동네 2곳: 1. 동대문구 청량리동(예상 통근 31분, 강점 통근·비용, 월세 유리) / 2. 동대문구 이문동(예상 통근 38분, 강점 비용·공원, 월세만 예산 내)
```

```text
조건에 맞는 동네가 없어요. 바꿔 볼 조건: 최대 통근 50분이면 3곳 / 면적을 20㎡ 이하·20~40㎡·40~60㎡로 넓히면 2곳
```

## 8. LLM Summary

전달: 동 이름, 순위, 예상 통근과 통근 기준(`work_location.label`), 대표 시세와 시세 기준(동·구 추정), 관리비 미포함 표시, 전세·월세 추천과 금리 기준 월, 강점, 완화 제안.

제외: 내부 점수, 가중치 상세, 사용자가 말한 직장 위치 원문, 캐시 키.

## 9. 부족 정보와 reason code

| state 경로 | 조건 | reason code |
| --- | --- | --- |
| `conditions.work.address` | 항상 | `HOUSING_WORK_ADDRESS_REQUIRED` (직장 위치: 역·구·동) |
| `conditions.commute.maxMinutes` | 항상 | `HOUSING_COMMUTE_REQUIRED` |
| `conditions.budget.depositMaxKrw` | 항상 | `HOUSING_DEPOSIT_REQUIRED` |
| `conditions.budget.monthlyRentMaxKrw` | 월세 선택 | `HOUSING_MONTHLY_RENT_REQUIRED` |
| `conditions.housing.rentTypes` | 항상 | `HOUSING_RENT_TYPE_REQUIRED` |

전월세 reason code (설계서 6):

| 코드 | 뜻 |
| --- | --- |
| `ONLY_JEONSE_FITS` | 전세만 예산에 맞음 |
| `ONLY_MONTHLY_FITS` | 월세만 예산에 맞음 |
| `MARKET_JEONSE` | 비교 결과 전세 유리 (+0.5%p 초과) |
| `MARKET_MONTHLY` | 비교 결과 월세 유리 (−0.5%p 미만) |
| `SIMILAR` | ±0.5%p 이내, 경계 포함 |
| `NOT_COMPARABLE` | 같은 유형·면적 조합이 없거나 계산할 수 없음 |

## 10. 오류와 실행 정책

| kind | code | retryable | 발생 조건 |
| --- | --- | --- | --- |
| INPUT | `HOUSING_ADDRESS_NOT_FOUND` | 아니요 | 역·동으로 직장 위치를 찾지 못함 (4.1) |
| INPUT | `HOUSING_ADDRESS_OUT_OF_RANGE` | 아니요 | 서울 밖 지역 이름 (4.1) |
| INPUT | `HOUSING_ADDRESS_AMBIGUOUS` | 아니요 | 같은 이름의 동이 여러 구에 있음. `detail.candidates`에 후보 (4.1) |
| INPUT | 입력 검증 오류 | 아니요 | 범위·조합 오류(4절). Pydantic 검증에서 막는다 |
| INPUT | `BAD_REQUEST` | 아니요 | 지원하지 않는 `ranking_method`(`RERANKED`) |
| TRANSIENT | `UPSTREAM_UNAVAILABLE` | 예, 1회 | 시세나 금리가 한 번도 적재되지 않음 |
| TRANSIENT | `TIMEOUT` | 예, 1회 | 제한 시간 초과 |

INPUT 오류 3개(`HOUSING_ADDRESS_*`)는 모두 422다. 직장 위치 찾기와 통근 시간은 저장된 데이터로 직접 계산하므로 외부 API 오류가 나지 않는다. Tool은 읽기 전용이며 같은 입력·버전 재호출에 안전해야 한다.

## 11. 개인정보와 로그

| 위치 | 포함 | 제외 |
| --- | --- | --- |
| Request | 추천에 필요한 조건 | 프로필 전체·user_id |
| ToolResult | 추천 계산 결과 | 외부 원문·비밀정보 |
| Card | 표시용 추천 결과 | 내부 점수·직장 상세 주소 |
| LLM | 카드 설명용 최소 정보 | 내부 점수·원본 주소 |
| log | request/result ID, 상태, 시간 | 직장 위치 원문·예산 원값·사용자 문장 |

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

결과 없음 예시:

```json
{
  "status": "NO_RESULT",
  "data": {
    "method": "WEIGHTED",
    "candidate_count": 0,
    "regions": [],
    "relax_suggestions": [
      {"path": "conditions.commute.maxMinutes", "value": 50, "region_count": 3},
      {"path": "conditions.housing.areaBands", "value": ["UNDER_20", "A20_40", "A40_60"], "region_count": 2}
    ]
  }
}
```

- [ ] 원 단위 변환과 경계값
- [ ] 선호 조건 5종만 사용, 기본값 `[COMMUTE, COST]`
- [ ] 관리비 필터 제외
- [ ] 거래 0건 동 제외
- [ ] 조합 중 하나라도 통과하면 동 통과, 월세는 보증금·월세 둘 다
- [ ] DONG/GU 추정과 표본 수, 대표 조합 선택 순서
- [ ] 전월세 ±0.5%p 경계와 `NOT_COMPARABLE`
- [ ] 동점 처리로 같은 입력에 같은 순위
- [ ] LLM 재정렬이 후보·수치를 변경하지 않음
- [ ] `NO_RESULT`와 완화 제안 순서·멈추는 값
- [ ] 완화 제안을 적용해 다시 부르면 `candidate_count`가 `region_count`와 같음, 같은 조건이면 같은 결과 (5.1)
- [ ] `fallbackText` 500자 이내, 주소·예산 원값 없음
- [ ] `[담당자 확인 필요]` 정렬 비교 평가 지표(평가 데이터셋 작업, 설계서 8)
- [ ] `[담당자 확인 필요]` 알고리즘 구현(ai #41·#42) 중 바뀌는 출력 필드 세부

## 13. 변경 이력

| 변경일 | 버전 | 변경 내용 | 작성자 / 승인자 |
| --- | --- | --- | --- |
| 2026-12-17 | v0.1 | 기존 혜빈 명세를 공통 계약에 맞춰 옮긴 초안 | 소민 / - |
| 2026-12-22 | v0.2 | 지역추천 설계서 v1.0 반영: 면적 목록 `area_bands`, 통근 직접 계산·캐시, 거래 0건 동 제외, 기본 우선순위, 출력 모델(`MarketPrice`·`TypeAdvice`·`RelaxSuggestion`), `NOT_COMPARABLE`, `fallbackText` 템플릿 | 혜빈 / - |
| 2026-12-27 | v0.3 | ai #41 구현 반영: 직장 위치를 지하철역·구·동으로 받고 외부 지오코딩을 쓰지 않음(4.1), `work_location` 출력 추가, 오류 코드 정리(`HOUSING_ADDRESS_AMBIGUOUS` 추가, `EXTERNAL_API_ERROR` 삭제, `UPSTREAM_UNAVAILABLE`·`BAD_REQUEST` 추가), `RERANKED` 미지원 표시, 내부 점수 미포함 확정, `TypeAdvice`는 #42에서 채움 | 혜빈 / - |
| 2026-12-27 | v0.3 | PR 리뷰 반영(소민): 못 찾음 안내를 "지하철역이나 동 이름(예: 강남역, 역삼동)"으로 바꿈(구만 말하면 못 찾으므로), 겹치는 법정동 후보에 같은 이름의 행정동이 있는 구도 넣음(4.1) | 혜빈 / - |
| 2026-12-27 | v0.4 | ai #42 구현 반영: `TypeAdvice` 채움(전환율 소수 둘째 자리, 금리·기준 월은 비교했을 때만), 같은 조합 여러 개일 때 고르는 순서(6.1) | 혜빈 / - |
| 2026-12-28 | v0.5 | ai #43: 조건 바꿔 다시 추천(5.1). 병합·입력 만들기는 Runtime, Tool은 상태 없이 전체 조건으로 다시 계산, 완화 제안 적용 결과 확인 테스트, 검수 기준 1줄 추가 | 혜빈 / - |
| 2026-12-29 | v0.6 | ai #70: 7절 `props` 필드 표 추가(전환율·금리·기준 월, `workLocation`, `relaxSuggestions` camelCase), 완화 제안 문장을 전체 목록 기준으로 바꿈, 카드 = Tool 결과 테스트 | 혜빈 / - |
| 2026-12-29 | v0.6 | PR #140 리뷰 반영(소민): 제안 버튼은 `path`·`value`를 그대로 보내지 않고 `conditions.update` payload를 만들어 보낸다고 고침(5.1·6.2·7절, payload 예시 추가) | 혜빈 / - |
| 2026-12-30 | v0.6 | PR #144 리뷰 반영(소민): 9절 표에 빠져 있던 거래 유형(`rent_types`, 4절 필수) 행 `HOUSING_RENT_TYPE_REQUIRED` 추가(ai #145에서 쓰는 코드) | 혜빈 / - |
