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
| 7 | `uv run python -m app.domains.housing.batch.build_life_factors` | `data/raw/life/`, `juso`, `umd_boundary` | `data/processed/life_factors.csv` | #37 |
| 8 | `uv run python -m app.domains.housing.batch.build_subway_network` | `data/raw/subway/`, `umd_boundary` | `data/processed/subway_{lines,stops,links}.csv` | #40 |
| 9 | `uv run python -m app.domains.housing.batch.download_bus` | 서울시 노선정보조회 API | `data/raw/bus/{YYYYMM}/` | #40 |
| 10 | `uv run python -m app.domains.housing.batch.build_bus_network` | `data/raw/bus/`, `umd_boundary` | `data/processed/bus_{lines,stops,links}.csv` | #40 |
| 11 | `uv run python -m app.domains.housing.batch.load_tables` | `data/processed/` | DB 테이블 (`--datasets`로 골라 넣기) | #108, #40 |

- `data/`는 git에 올리지 않아요. 원본 파일은 각자 받아요.
- 국토부 다운로드와 버스 다운로드는 `.env`의 `HOUSING_DATA_GO_KR_API_KEY`(공공데이터포털 Decoding 키), 금리 수집은 `HOUSING_ECOS_API_KEY`(한국은행 ECOS 인증키)가 필요해요. 버스는 공공데이터포털에서 "서울특별시 노선정보조회 서비스"를 활용신청해야 해요.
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

## 6. 생활 지표 `life_factors.csv`

법정동마다 안전·편의시설·공원 점수(0~100)를 만들어 `region_dongs.factor_scores`에 넣어요. 지역추천에서 사용자가 고른 생활 조건의 점수로 써요.

| 컬럼 | 설명 |
| --- | --- |
| `bjd_code` | 법정동코드 |
| `factor_scores` | `{"SAFETY": 52.3, "CONVENIENCE": 81.0, "PARK": 44.6}` |
| `factor_base_date` | 계산한 날 |
| `area_km2` | 생활 범위의 넓이(㎢) |
| `gu_crime_rate` | 속한 구의 주민 1천 명당 5대 범죄 건수 |
| `bar_count`, `police_count`, `store_count` | 생활 범위 안 주점·경찰관서·편의시설 수 |
| `park_area_m2` | 생활 범위 안 공원 면적(㎡) |

**원본 파일** (`data/raw/life/`, 파일 이름의 날짜가 가장 늦은 것을 읽어요)

| 지표 | 원본 |
| --- | --- |
| 안전 | 경찰청 범죄 발생 지역별 통계, 행정안전부 법정동별 주민등록 인구, 경찰청 지구대·파출소·치안센터 주소 |
| 편의시설·주점 | 소상공인시장진흥공단 상가(상권)정보 (서울) |
| 공원 | `park_area/` 아래 서울시 도시계획시설(공간시설) UQ153, 생활권계획 생활서비스시설_공원 ZON216 |
| 경찰관서 위치 | 도로명주소 주소DB `data/raw/juso/rnaddrkor_seoul.txt` |

### 생활 범위와 점수

생활 시설은 동 경계와 상관없이 가까운 곳을 쓰기 때문에, 동 경계를 바깥으로 800m 넓힌 영역(이하 **생활 범위**) 안의 시설을 세요. 800m는 평균 걷는 속도(시속 4.8km)로 약 10분 거리예요. 직선거리라서 실제 길은 따지지 않아요. 생활 범위가 넓은 동일수록 시설이 많이 잡히므로 수나 면적을 생활 범위 넓이로 나눈 ㎢당 밀도로 비교해요.

점수는 서울 법정동 안의 순위(백분위)로 매겨요. 지표마다 단위가 달라(건수, 면적, 비율) 그대로 더할 수 없어서, 가장 낮은 동이 0, 가장 높은 동이 100이 되게 맞췄어요. 값이 같은 동은 같은 점수를 받아요.

### 안전 (SAFETY)

행정안전부 지역안전지수 범죄 분야의 지표와 가중치를 따랐어요. 공식 지수가 이미 지표별 비중을 정해 두었기 때문에 우리가 임의로 정하지 않았어요.

| 지표 | 가중치 | 계산 |
| --- | --- | --- |
| 5대 범죄율 | 50 | 구의 살인·강도·성폭력·절도·폭력 건수 ÷ 주민등록 인구. 적을수록 높은 점수 |
| 주점 | 10 | 주점 밀도. 적을수록 높은 점수 |
| 경찰관서 | 17.29 | 지구대·파출소·치안센터 밀도 |

범죄 통계는 구 단위까지만 공개돼서 같은 구의 동은 범죄율이 같아요. 동 사이 차이는 주점과 경찰관서가 만들어요.

경찰관서 파일에는 좌표가 없고 주소만 있어요. 주소DB로 법정동을 찾고, 그 동의 중심점에 있다고 보고 세요. 경계가 생활 범위에 닿는 동을 통째로 세면 작은 동이 모인 곳(문래동1~6가 등)에서 같은 경찰관서를 여러 번 세게 되기 때문이에요.

### 편의시설 (CONVENIENCE)

혼자 사는 사람이 자주 가는 편의점·슈퍼마켓·약국·세탁소와 동네 의원 수예요. 의원 중 성형외과·피부/비뇨기과는 미용 목적이 많고 일부 지역에 몰려 있어서, 방사선 진단·병리 검사 의원은 사람이 직접 찾아가는 곳이 아니어서 빼요.

### 공원 (PARK)

생활 범위 안에 걸친 공원 면적이에요. 공원이 생활 범위 밖으로 나간 부분은 세지 않아요.

기본은 서울시 도시계획시설 공원(UQ153)이에요. 법으로 지정된 공원 구역이라 기준이 분명해요. 다만 도시자연공원과 묘지공원은 뺐어요. 도시자연공원은 산 전체가 들어가서 산 옆 동의 점수가 크게 부풀고, 묘지공원은 산책 공간으로 보기 어려워요.

도시계획시설 공원에는 한강공원과 올림픽공원이 없어요. 그래서 생활권계획 공원(ZON216)에서 강변공원(한강공원 11곳, 중랑천·안양천·탄천 둔치)과 기타공원(올림픽공원, 용산가족공원 등)을 더해요. 두 파일이 겹치는 곳은 한 번만 세요.

창덕궁·창경궁·종묘 같은 고궁은 도시계획상 근린공원이라 공원에 들어가요.

## 7. 대중교통 노선 지도 (통근 계산, #40)

통근 시간을 외부 길찾기 API 없이 계산하려고 지하철·버스 노선 지도를 `transit_lines`·`transit_stops`·`transit_links`에 넣어요. 계산 규칙은 jipge-docs 지역추천 설계서 4.4절을 따라요.

**원본**

| 원천 | 받는 곳 | 형식 |
| --- | --- | --- |
| 서울시 역사마스터 정보 (서울 열린데이터광장) | `data/raw/subway/서울시 역사마스터 정보.csv` | CSV, CP949 |
| 서울교통공사 역간거리 및 소요시간 (OA-12034) | `data/raw/subway/서울교통공사 역간거리 및 소요시간_YYMMDD.csv` | CSV, CP949 |
| 서울시 노선정보조회 서비스 (`ws.bus.go.kr`) | `download_bus`가 `data/raw/bus/{YYYYMM}/`에 저장 | JSON |
| 법정동 경계 (서울 경계 판단) | `data/raw/umd_boundary/` | SHP |

**순서**: 8 → 9 → 10 → 11(`--datasets TRANSIT_NETWORK`). 월 1회 다시 받아요.

- 버스는 서울 출퇴근 노선(간선·지선·마을·광역·순환)만 받아요. 2026-12 기준 668개라 하루 호출 한도(1,000건) 안에 끝나요. 한도에 걸리면 다음 날 다시 실행하면 이어 받아요.
- 지하철·버스 CSV는 둘 다 있어야 적재돼요. 세 테이블을 한 트랜잭션에서 지우고 다시 넣고, 끝나면 통근 캐시(Valkey `commute:*`)를 지워요.
- 2026-12 결과: 지하철 노선 18·역 390·구간 768(GTX-A 제외), 버스 노선 658·정류소 10,706·구간 33,641

**계산 확인**: `uv run python -m app.domains.housing.batch.check_commute --lat 37.5663 --lng 126.9779` — 직장 좌표를 넣으면 동마다 통근 시간을 보여 줘요. 좌표와 결과는 저장하지 않아요.
