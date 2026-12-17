# housing — 추천 데이터 (담당: 혜빈)

지역추천·시세에 쓰는 원본 데이터를 받고 정리하는 배치 설명이에요. 공통 문서는 jipge-docs, 이 도메인에만 해당하는 형식·규칙은 여기에 적어요.

## 1. 배치 목록

| 순서 | 명령 | 읽는 곳 | 만드는 곳 | Issue |
| --- | --- | --- | --- | --- |
| 1 | `uv run python -m app.domains.housing.batch.build_region_dongs` | `data/raw/bjd_code`, `adm_mapping`, `umd_boundary` | `data/processed/region_dongs.csv` | #34 |
| 2 | `uv run python -m app.domains.housing.batch.download_rent` | 국토부 전월세 API | `data/raw/rent/` | #35 |
| 3 | `uv run python -m app.domains.housing.batch.parse_rent` | `data/raw/rent/` | `data/processed/rent_transactions.csv` | #35 |
| 4 | `uv run python -m app.domains.housing.batch.download_trade` | 국토부 매매 API | `data/raw/trade/` | #36 |
| 5 | `uv run python -m app.domains.housing.batch.parse_trade` | `data/raw/trade/` | `data/processed/sale_transactions.csv` | #36 |
| 6 | `uv run python -m app.domains.housing.batch.collect_base_rate` | 한국은행 ECOS API | `data/raw/base_rate/`, `data/processed/base_rates.csv` | #39 |

- `data/`는 git에 올리지 않아요. 원본 파일은 각자 받아요.
- 국토부 다운로드는 `.env`의 `HOUSING_DATA_GO_KR_API_KEY`(공공데이터포털 Decoding 키), 금리 수집은 `HOUSING_ECOS_API_KEY`(한국은행 ECOS 인증키)가 필요해요.
- 매일 자동 실행은 데이터 갱신 배치(#44)에서 설정해요.

## 2. 국토부 실거래 다운로드 (전월세·매매 공통)

- 범위: 서울 25개 구 × 주택 유형 4종(APT, ROW_HOUSE, OFFICETEL, DETACHED) × 최근 25개월
- 저장: `data/raw/{rent|trade}/{유형}/{구 코드}/{YYYYMM}_p{페이지}.xml` (응답 그대로)
- 이미 받은 달은 건너뛰어요. 최근 2개월은 신고 기한(계약 후 30일) 때문에 거래가 늘어나므로 매번 다시 받아요.
- 호출 제한(API별 하루 10,000회)에 걸리면 그 유형만 멈추고, 다음 실행 때 이어서 받아요.
- 연립다세대 매매만 서비스 이름 끝에 `2`가 붙어요(`RTMSDataSvcRHTrade2`).

## 3. 전월세 거래 `rent_transactions.csv`

시세 통계(`market_price_stats`, #38)를 계산하는 재료예요.

| 컬럼 | 설명 |
| --- | --- |
| `bjd_code`, `gu_code` | 법정동코드(10자리), 구 코드(5자리). "구 코드 + 동 이름"으로 찾아요 |
| `building_type` | APT / ROW_HOUSE / OFFICETEL / DETACHED |
| `rent_type` | 월세 0이면 JEONSE, 아니면 MONTHLY |
| `contract_type` | NEW / RENEWAL. **빈칸은 NEW**(종전 보증금이 없어 신규와 같은 모양) |
| `deposit_manwon`, `monthly_rent_manwon` | 만원 |
| `area_m2`, `area_basis` | 전용면적(EXCLUSIVE). 단독·다가구는 전용면적이 없어 계약면적(CONTRACT, `totalFloorAr`) |
| `area_band` | UNDER_20 / A20_40 / A40_60 / OVER_60 (경계값은 위 구간, 예: 40㎡ → A40_60) |
| `deal_date`, `building_name`, `floor` | 계약일, 건물 이름(단독은 빈칸), 층(없으면 빈칸) |

신규만 쓰기, 최근 2년, 동 거래 5건 미만이면 구 단위로 바꾸기는 집계(#38)에서 해요.

## 4. 매매 거래 `sale_transactions.csv`

테이블 정의서 v2.0의 `sale_transactions`와 같은 컬럼이에요. 위험분석(화영)이 매매 시세를 조회할 때 써요.

| 컬럼 | 설명 |
| --- | --- |
| `bjd_code` | 법정동코드 |
| `building_type` | APT / ROW_HOUSE / OFFICETEL / DETACHED |
| `building_name` | 단지·건물 이름. 단독·다가구는 빈칸 |
| `jibun` | 지번. **단독·다가구는 원본에서 가려져(`2**`) 빈칸** → 같은 건물을 찾을 수 없어 같은 동 중앙값만 써요 |
| `exclusive_area` | 전용면적(㎡, 소수 둘째 자리). **단독·다가구는 연면적**(건물째 거래) |
| `floor` | 층. 단독·다가구는 빈칸 |
| `price_manwon` | 거래가(만원) |
| `deal_date` | 계약일 |

**시세가 아니라서 빼는 거래**

| 제외 | 이유 | 2026-12 기준 건수 |
| --- | --- | --- |
| 계약 해제 (`cdealType`) | 취소된 거래 | 14,547 |
| 직거래 (`dealingGbn`) | 가족 간 거래 등 시세보다 낮은 경우가 많음. 아파트 중간값이 중개거래의 절반 이하 | 25,774 |
| 토지임대부 (`landLeaseholdGbn=Y`) | 땅값이 빠진 가격 | 47 |
| 법정동 없음 | 구 코드와 동 이름이 맞지 않는 원본 오류 | 4 |

## 5. 기준 금리 `base_rates.csv`

전월세 전환율 계산(D-27)에 쓰는 금리예요. 테이블 정의서 v2.0의 `base_rates`와 같은 컬럼이에요.

| 컬럼 | 설명 |
| --- | --- |
| `base_month` | 기준 월 (YYYY-MM) |
| `rate` | 연 % |
| `source` | 출처 이름 |

- 출처: 한국은행 ECOS 통계표 `121Y002` 예금은행 수신금리(신규취급액 기준) → 항목 `BEABAA211` 정기예금
- 최근 25개월을 받아요. 한국은행은 1~2개월 늦게 발표하므로 최근 달은 비어 있을 수 있고, 계산에는 가장 최근 값을 써요.
- 갱신 주기는 월 1회예요(NFR-034).
