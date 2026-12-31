# `policy_judge_eligibility` Tool 입출력 명세 v0.2

> v0.1은 소민이 기존 용현 명세를 v2.1 기준으로 재구성한 초안이다. v0.2는 용현이 2026년 공고 원문을 읽고 **월세 지원 정책 2개(국토부·서울시 청년월세)** 기준으로 입력·출력·reason code·Card DTO를 채웠다. SH 청년 매입임대·청년안심주택은 공고 수집 방식을 먼저 정한 뒤(M1 이후) 이 명세에 추가한다.
>
> 정책별 판정 조건, 기준값, 근거 쪽수는 jipge-docs [정책 판정 설계서 v1.0](https://github.com/team-soragae/jipge-docs/blob/main/design/집게-정책-판정-설계서-v1.0.md)에 있다. 이 문서는 Tool이 주고받는 형식만 정한다.

## 1. 기본 정보와 책임

| 항목 | 내용 |
| --- | --- |
| 담당자 | 용현 |
| 상태 | 초안 v0.2 (국토부·서울시 청년월세 2개 확정 제안) |
| Task | `JUDGE_ELIGIBILITY`, `SIMULATE_ELIGIBILITY` |
| 관련 | REQ-033~038, D-30~33, NFR-005·018 |
| 회원 전용 | 아니요 |
| 읽기 전용 | 예 |
| 함수 | `async def policy_judge_eligibility(req: PolicyJudgeRequest) -> ToolResult[PolicyJudgeData]` |

하는 일: 규칙 판정, 고정 근거, 부족 정보, What-if 차이, 월세 지원 주거비 비교.

하지 않는 일: 실제 수급 확정, 자유 질문 RAG, 사용자 답변 생성, 프로필 저장.

## 2. 호출 조건

| 항목 | 내용 |
| --- | --- |
| 선행 작업 | profile·state·overrides 조립 |
| 필수 state | 없음, 부분 판정 허용 |
| 권한 | 비회원 사용 가능 |
| 사용자 ID | 사용하지 않음 |
| 의존 데이터 | 정책 규칙 버전·고정 근거 |

## 3. Task 인자

| 필드 | 타입 | 필수 | nullable | 기본값 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `policy_ids` | `list[PolicyId]` | 아니요 | 아니요 | 지원 정책 전체 | 판정 정책 |
| `overrides` | `dict[state_path, JSON]` | What-if | 예 | `null` | 가정으로 바꿀 값만 |

`PolicyId` (v0.2):

| 값 | 정책 | 상태 |
| --- | --- | --- |
| `MOLIT_YOUTH_MONTHLY_RENT` | 국토부 청년월세 지원 | 확정 제안 |
| `SEOUL_YOUTH_MONTHLY_RENT` | 서울시 청년월세 지원 | 확정 제안 |
| `SH_YOUTH_PURCHASE_RENTAL` | SH 청년 매입임대 | M1 이후. 요청하면 `NOT_SUPPORTED` |
| `YOUTH_SAFE_HOUSING` | 청년안심주택 | M1 이후. 요청하면 `NOT_SUPPORTED` |

## 4. Tool 입력

Tool 입력 필드는 snake_case, 값을 가져오는 state 경로는 camelCase다(공통 계약 2.1·5.3절). 모든 판정 필드는 nullable이며 `null`은 "모름"이다. 모르는 값을 `0`, `false`, `[]`로 바꾸지 않는다(공통 계약 3절).

### 4.1 사람

| Tool 입력 | state 경로 | 타입 | 범위·enum | 사용 정책 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `person.birth_date` | `conditions.person.birthDate` | `date` | ISO date | 공통 | 나이(출생연도), 국토부 30세 여부(만 나이) |
| `person.lives_with_parents` | `conditions.person.livesWithParents` | `bool` | - | 공통 | 부모와 같은 주소에 사는지 |
| `person.marital_status` | `conditions.person.maritalStatus` | enum | `NEVER_MARRIED`, `MARRIED`, `PREVIOUSLY_MARRIED` | 공통 | 국토부 원가구 면제, 서울 신청 유형 |
| `person.has_children` | `conditions.person.hasChildren` | `bool` | - | 공통 | 국토부 미혼부·모 면제, 서울 유형(신혼부부 무자녀, 한부모) |
| `person.spouse_birth_date` | `conditions.person.spouseBirthDate` | `date` | ISO date | 서울 | `MARRIED`일 때만. 배우자도 청년이어야 함 |
| `person.military_service_months` | `conditions.person.militaryServiceMonths` | `int` | 0 이상 | 서울 | 의무복무 개월 수. 연령 상한 연장. 0은 해당 없음 |

### 4.2 가구·소득·재산

| Tool 입력 | state 경로 | 타입 | 단위 | 사용 정책 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `household.size` | `conditions.household.size` | `int` | 명 | 국토부 | 청년가구 가구원 수(본인+배우자+자녀 등, 부모 제외) |
| `income.household_monthly_krw` | `conditions.income.householdMonthlyKrw` | `int` | 원 | 국토부 | 청년가구 세전 월소득(근로·사업소득) |
| `income.health_insurance_dependent` | `conditions.income.healthInsuranceDependent` | `bool` | - | 서울 | 건강보험 피부양자인지 |
| `income.insured_household_size` | `conditions.income.insuredHouseholdSize` | `int` | 명 | 서울 | 건강보험상 가구원 수. 피부양자면 부양자 기준 |
| `income.insured_household_monthly_krw` | `conditions.income.insuredHouseholdMonthlyKrw` | `int` | 원 | 서울 | 건강보험 기준 월소득. 피부양자면 부양자 소득 |
| `origin_household.size` | `conditions.originHousehold.size` | `int` | 명 | 국토부 | 원가구(청년가구+부모) 가구원 수 |
| `origin_household.monthly_income_krw` | `conditions.originHousehold.monthlyIncomeKrw` | `int` | 원 | 국토부 | 원가구 세전 월소득 합계 |
| `origin_household.total_assets_krw` | `conditions.originHousehold.totalAssetsKrw` | `int` | 원 | 국토부 | 원가구 총재산가액(부채 차감 후) |
| `asset.general_krw` | `conditions.asset.generalKrw` | `int` | 원 | 공통 | 일반재산: 토지·건축물·주택 + 임차보증금. 자동차 제외, 부채 미차감 |
| `asset.car_value_krw` | `conditions.asset.carValueKrw` | `int` | 원 | 공통 | 자동차 시가표준액 |
| `asset.deposit_loan_krw` | `conditions.asset.depositLoanKrw` | `int` | 원 | 국토부 | 임차보증금 마련 대출 잔액(차감용) |
| `asset.owns_home` | `conditions.asset.ownsHome` | `bool` | - | 공통 | 주택·분양권·입주권·공유지분 소유. 오피스텔 제외 |
| `asset.owns_residential_officetel` | `conditions.asset.ownsResidentialOfficetel` | `bool` | - | 서울 | 주거용 오피스텔 소유 |

- 소득 해석(결정): 사용자 입력값은 그대로 받는다. 국토부는 소득평가액 기준이라 규칙 엔진이 근로·사업소득 30%를 공제해 비교하고, 서울시는 공제 없이 비교한다. 정책별 계산은 설계서 4절.
- 서울 소득 필드 보완: `health_insurance_dependent=false`이고 `household.size=1`이면 Adapter가 `insured_household_size=1`, `insured_household_monthly_krw=household_monthly_krw`로 채우고 `assumptions`에 `ADAPTER_DERIVED_SINGLE_INSURED`로 기록한다.

### 4.3 지금 사는 집(임대차)

| Tool 입력 | state 경로 | 타입 | 범위·enum | 사용 정책 | 설명 |
| --- | --- | --- | --- | --- | --- |
| `lease.sigungu_code` | `conditions.lease.sigunguCode` | `str` | 5자리 | 서울 | 임차 주택 위치. 서울은 `11`로 시작 |
| `lease.tenure_type` | `conditions.lease.tenureType` | enum | `MONTHLY_RENT`, `JEONSE` | 공통 | 반전세·무보증 월세는 `MONTHLY_RENT` |
| `lease.is_public_rental` | `conditions.lease.isPublicRental` | `bool` | - | 공통 | 공공임대 거주. 공공지원민간임대는 `false` |
| `lease.deposit_krw` | `conditions.lease.depositKrw` | `int` | 원 | 서울 | 보증금 |
| `lease.monthly_rent_krw` | `conditions.lease.monthlyRentKrw` | `int` | 원 | 공통 | 관리비 제외 월세 |
| `lease.maintenance_fee_krw` | `conditions.lease.maintenanceFeeKrw` | `int` | 원 | 공통 | 주거비 비교용 관리비 |
| `lease.co_tenant_count` | `conditions.lease.coTenantCount` | `int` | 1 이상 | 공통 | 공동임차인 수. 분담액 = 금액 ÷ 인원 |
| `lease.landlord_relation` | `conditions.lease.landlordRelation` | enum | `NONE`, `PARENT`, `SPOUSE`, `OTHER_WITHIN_2ND_DEGREE` | 공통 | 임대인과의 관계 |
| `lease.contract_holder` | `conditions.lease.contractHolder` | enum | `SELF`, `RELATIVE_WITHIN_2ND_DEGREE`, `OTHER` | 공통 | 계약서상 임차인 |

- 이 `conditions.lease.*`는 "지금 사는 집"이다. 지역추천의 희망 조건(`conditions.budget.*`, `conditions.housing.*`)과 다르다.
- `co_tenant_count`가 `null`이면 1로 계산하고 `assumptions`에 `ASSUMED_SINGLE_TENANT`로 기록한다. 카드에 "공동계약이면 분담액 기준"을 안내한다.

### 4.4 수급·수혜 이력

| Tool 입력 | state 경로 | 타입 | 사용 정책 | 설명 |
| --- | --- | --- | --- | --- |
| `benefit.basic_livelihood_recipient` | `conditions.benefit.basicLivelihoodRecipient` | `bool` | 서울 | 기초생활수급(생계·의료·주거급여) 중인지 |
| `benefit.housing_benefit_rent_krw` | `conditions.benefit.housingBenefitRentKrw` | `int` | 국토부 | 주거급여 중 월차임분. 국토부 지원액에서 차감 |
| `benefit.seoul_housing_voucher_krw` | `conditions.benefit.seoulHousingVoucherKrw` | `int` | 서울 | 서울형 주택바우처 월 수령액. 서울 지원액에서 차감 |
| `benefit.current_programs` | `conditions.benefit.currentPrograms` | `list[BenefitProgram]` | 공통 | 지금 받고 있는 사업 |
| `benefit.past_programs` | `conditions.benefit.pastPrograms` | `list[BenefitProgram]` | 공통 | 지원이 끝난 사업 |

`BenefitProgram`: `MOLIT_YOUTH_MONTHLY_RENT`, `MOLIT_YOUTH_MONTHLY_RENT_SPECIAL_24`(국토부 한시 특별지원 24개월 수혜 완료), `SEOUL_YOUTH_MONTHLY_RENT`, `DISTRICT_YOUTH_MONTHLY_RENT`(자치구·타 지자체 현금성 월세지원), `SEOUL_YOUTH_ALLOWANCE`(서울 청년수당), `SELF_RELIANCE_YOUTH_RENT`(자립준비청년 월세·기숙사비).

빈 목록 `[]`은 "받는 사업 없음"을 확인한 값이고 `null`은 모름이다.

### 4.5 공통

| Tool 입력 | 타입 | 출처 | 설명 |
| --- | --- | --- | --- |
| `policy_ids` | `list[PolicyId]` | `[LLM_ARGUMENT, DEFAULT]` | 대상 정책 |
| `overrides` | `dict` | LLM_ARGUMENT | What-if 전용(REQ-037, ai #55) |
| `execution_context` | 공통 모델 | SERVER_CONTEXT | 기준일·규칙 버전 |

### 4.6 묻는 범위

- 판정에 영향이 없는 필드는 묻지 않는다. `missing_fields`에는 **그 값이 없어서 결과가 UNKNOWN이 된 필드만** 넣는다.
  - 예: 출생연도가 1986~2007년이면 `military_service_months`는 묻지 않는다.
  - 예: 국토부 원가구 면제(30세 이상, 혼인 이력, 미혼부·모)에 해당하면 `origin_household.*`를 묻지 않는다.
  - 예: `deposit_loan_krw` 없이도 재산 기준을 넘지 않으면 묻지 않는다.
- 아래는 판정 조건에 넣지 않고 카드에 **본인 확인 안내**(`notices`)로만 보여 준다: 전입신고, 1실 다수 전대차(국토부), 외국인·재외국민(서울), 공동임차인 1명만 신청 가능.

## 5. 처리 규칙과 버전

1. 정책별 입력을 규칙 필드로 매핑한다.
2. 조건별 PASS/FAIL/UNKNOWN을 계산한다(6.2절 `condition_id`).
3. 정책 상태를 집계한다: FAIL이 하나라도 있으면 `INELIGIBLE`, FAIL 없이 UNKNOWN이 있으면 `NEED_MORE_INFO`, 모두 PASS면 `ELIGIBLE`, 지원하지 않는 정책이면 `NOT_SUPPORTED`.
4. 중복 수혜는 조건 `DUPLICATE_BENEFIT`으로 3에 포함한다.
5. 규칙 버전에 고정된 근거(문서명·공고번호·쪽수)를 조건마다 연결한다.
6. `ELIGIBLE`인 월세 지원 정책에만 예상 지원액과 주거비 비교를 만든다.
7. What-if이면(`overrides`가 있으면) 원래 조건과 가정 조건을 각각 판정하고, 가정 결과를 돌려주면서 정책마다 원래 결과와의 차이를 `what_if_changes`에 넣는다(ai #55, 6.4절).

버전:

| 값 | v0.2 | 설명 |
| --- | --- | --- |
| `rule_version` | `policy-rules-2026.1` | 정책 규칙 묶음 버전. 기준 연도 + 개정 번호. 공고가 바뀌면 개정 번호를 올리고 이전 버전은 보존(D-32) |
| `data_version` | `NOT_APPLICABLE` | 공고 snapshot은 공고 연결(ai #54) 때 정한다 |
| 기준일 | `execution_context.evaluation_date` | 국토부 30세 여부(만 나이)에만 쓴다. 출생연도 범위는 규칙 버전에 고정 |

## 6. ToolResult 출력

`ToolResult[PolicyJudgeData]`는 공통 계약 6절 형식을 따른다.

- 공통 `status`: 요청한 정책 중 하나라도 `NEED_MORE_INFO`면 `NEED_MORE_INFO`, 아니면 `OK`.
- 공통 `missing_fields`: 모든 정책의 누락을 `(path, reason_code)`로 중복 제거하고 `required_by`에 정책 ID를 모은다. 정책 안에는 따로 두지 않는다.
- 공통 `basis.sources`: 결과에 쓴 근거 문서 전체.

### 6.1 `PolicyJudgeData`

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `policies` | `list[PolicyEligibility]` | 예 | 요청 순서대로 정책별 결과 |
| `cost_comparisons` | `list[HousingCostComparison]` | 예 | `ELIGIBLE`인 월세 지원 정책만. 없으면 `[]` |

### 6.2 `PolicyEligibility`

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `policy_id` | `PolicyId` | 예 | |
| `policy_name` | `str` | 예 | 표시명. 예: `국토부 청년월세 지원` |
| `eligibility_status` | enum | 예 | `ELIGIBLE`, `INELIGIBLE`, `NEED_MORE_INFO`, `NOT_SUPPORTED` |
| `conditions` | `list[ConditionResult]` | 예 | `NOT_SUPPORTED`면 `[]` |
| `benefit` | `BenefitEstimate \| null` | 예 | `ELIGIBLE`일 때만 |
| `notices` | `list[PolicyNotice]` | 예 | 안내 문구. 없으면 `[]` |
| `apply` | `ApplyInfo` | 예 | 신청처·신청 상태 |
| `rule_version` | `str` | 예 | 이 정책에 쓴 규칙 버전 |
| `what_if_changes` | `list[WhatIfChange] \| null` | 예 | What-if가 아니면 `null`, 달라진 점이 없으면 `[]` (6.4절) |

`ConditionResult`:

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `condition_id` | enum | 아래 표 |
| `result` | enum | `PASS`, `FAIL`, `UNKNOWN` |
| `reason_code` | `str` | 9절 |
| `required_paths` | `list[str]` | 이 조건에 쓴 state 경로 |
| `criterion_text` | `str` | 기준 문구(규칙 파일에 고정). 예: `기준 중위소득 60% 이하` |
| `safe_actual` | `str \| null` | 비민감 표시값만. 소득·재산은 원값 대신 `기준 이하`·`기준 초과` |
| `source` | `SourceRef` | 근거 문서·쪽수(공통 계약 6.1절) |

`condition_id`:

| 값 | 국토부 | 서울 | 내용 |
| --- | --- | --- | --- |
| `AGE` | ✅ | ✅ | 출생연도 범위(서울은 제대군인 연장) |
| `RESIDENCE_REGION` | - | ✅ | 서울 거주 |
| `LIVING_INDEPENDENTLY` | ✅ | ✅ | 부모와 따로 거주 |
| `HOUSEHOLD_TYPE` | - | ✅ | 1인 가구·신혼부부·한부모 중 하나 |
| `TENURE` | ✅ | ✅ | 월세(전세 불가) |
| `PUBLIC_RENTAL` | ✅ | ✅ | 공공임대 거주 아님 |
| `RENT_LIMIT` | - | ✅ | 보증금·월세 상한 |
| `LANDLORD_RELATION` | ✅ | ✅ | 임대인 관계 제한 |
| `CONTRACT_HOLDER` | ✅ | ✅ | 계약 명의 |
| `HOME_OWNERSHIP` | ✅ | ✅ | 무주택 |
| `INCOME` | ✅ | ✅ | 소득 기준 |
| `ASSET` | ✅ | ✅ | 재산 기준 |
| `CAR_VALUE` | - | ✅ | 차량가액 기준 |
| `ORIGIN_HOUSEHOLD` | ✅ | - | 원가구 소득·재산 또는 면제 |
| `BASIC_LIVELIHOOD` | - | ✅ | 기초생활수급자 아님 |
| `DUPLICATE_BENEFIT` | ✅ | ✅ | 중복 수혜·수혜 이력 |

`BenefitEstimate`:

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `monthly_amount_krw` | `int` | 예상 월 지원액(차감 후) |
| `max_months` | `int` | 국토부 24, 서울 12 |
| `total_max_krw` | `int` | `monthly_amount_krw × max_months` |
| `deduction_krw` | `int` | 주거급여 월차임분 또는 서울형 주택바우처 차감액. 없으면 0 |
| `calculation_code` | `str` | `MOLIT_RENT_SUPPORT_V1`, `SEOUL_RENT_SUPPORT_V1` |

`PolicyNotice`: `code: str`, `severity: INFO | WARNING`, `safe_message: str`. 코드 목록은 설계서 6절.

`ApplyInfo`: `apply_url: HttpUrl`, `application_status: UPCOMING | OPEN | CLOSED | ALWAYS_OPEN`, `period_text: str`. v0.2는 2026년 공고 기준이라 두 정책 모두 `CLOSED`.

### 6.3 `HousingCostComparison`

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `policy_id` | `PolicyId` | |
| `before_monthly_krw` | `int` | 지원 전 = 월세 분담액 + 관리비 분담액 |
| `after_monthly_krw` | `int` | 지원 후 = max(0, 월세 분담액 − 월 지원액) + 관리비 분담액 |
| `monthly_support_krw` | `int` | `BenefitEstimate.monthly_amount_krw`와 같음 |
| `support_months` | `int` | `BenefitEstimate.max_months`와 같음 |
| `calculation_code` | `str` | `HOUSING_COST_COMPARE_V1` |
| `is_estimate` | `bool` | 항상 `true`. 실제 수급 확정 아님 |

- `maintenance_fee_krw`가 `null`이면 비교하지 않고 `missing_fields`에 `conditions.lease.maintenanceFeeKrw`를 넣는다(정책정의서 7절 "추가 정보가 필요하면 비교하지 않는다").
- 탭의 `compare_housing_cost`는 이 계산을 재사용하는 진입점이고, `HousingCostCompareCard`는 탭에서만 쓴다(공통 계약 7.3절).
- 공공임대(SH 청년 매입임대·청년안심주택)와 대출 이자는 비교에 넣지 않는다(REQ-038, ai #56).

### 6.4 What-if (`overrides`, ai #55)

입력: `overrides`는 `{state 경로: 가정값}`이다. 경로는 4.1~4.4절의 state 경로(예: `conditions.income.householdMonthlyKrw`, `conditions.lease.sigunguCode`)만 쓸 수 있다. 값 `null`은 "모름"으로 가정한다.

처리:

- 원래 조건(요청)에 가정값만 덮어쓴 사본으로 다시 판정한다. 원래 조건·프로필·세션 state는 바꾸지 않는다(REQ-037, D-06).
- `data`·`status`·`missing_fields`·`cost_comparisons`는 **가정 조건 기준**이다.
- `warnings`에 `POLICY_WHAT_IF_RESULT`(INFO, "가정한 조건으로 다시 판정한 결과예요. 저장된 조건은 바뀌지 않았어요.")를 넣는다.

`WhatIfChange` (원래 결과 → 가정 결과 차이 하나):

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `kind` | enum | `ELIGIBILITY_STATUS`(정책 상태), `CONDITION_RESULT`(조건 결과), `MONTHLY_BENEFIT`(예상 월 지원액) |
| `condition_id` | `ConditionId \| null` | `CONDITION_RESULT`일 때만 |
| `before` | `str \| int \| null` | 원래 결과. 상태·조건은 enum 값, 월 지원액은 원(지원 대상이 아니면 `null`) |
| `after` | `str \| int \| null` | 가정 결과 |

- 판정 결과만 담고 입력 원값(소득·재산 등)은 담지 않는다(11절).

## 7. Card DTO

| 항목 | 내용 |
| --- | --- |
| type | 실제 조건: `PolicyResultCard`(주거비 비교 포함, D-33) / What-if: `WhatIfResultCard`(ai #55) |
| schemaVersion | `1` |
| 제외 | 내부 규칙식, 소득·재산 원값, `required_paths` |
| 마스킹 | `safe_actual`만 표시 |

`PolicyResultCard.props` (camelCase):

| 필드 | 원본 |
| --- | --- |
| `policies[].policyId`, `policyName`, `status` | `PolicyEligibility` |
| `policies[].conditions[]` | `conditionId`, `result`, `reasonCode`, `criterionText`, `safeActual`, `source { title, page }` |
| `policies[].benefit` | `monthlyAmountKrw`, `maxMonths`, `totalMaxKrw` 또는 `null` |
| `policies[].costComparison` | 같은 정책의 `HousingCostComparison`(`beforeMonthlyKrw`, `afterMonthlyKrw`, `monthlySupportKrw`) 또는 `null` |
| `policies[].notices[]` | `code`, `severity`, `message` |
| `policies[].apply` | `url`, `applicationStatus`, `periodText` |
| `missingFields[]` | `path`, `label`(입력 카드용 한국어 이름), `requiredBy` |
| `ruleVersion`, `evaluationDate` | ToolResult |

`fallbackText` 템플릿(LLM 미사용, 500자 이내):

```text
{정책명}: {상태 라벨}[(월 최대 {월 지원액}원)] / {정책명}: {상태 라벨}[(추가 정보: {필드 라벨, 최대 3개})]
```

상태 라벨: `ELIGIBLE` 자격 충족 가능, `NEED_MORE_INFO` 추가 확인 필요, `INELIGIBLE` 자격 미충족, `NOT_SUPPORTED` 판정 미지원.

## 8. LLM Summary

전달: 정책 상태, 조건별 `reason_code`·`safe_actual`, root `missing_fields`, benefit, `notices`, 고정 근거, 주거비 비교.

`safe_actual`은 비민감 표시값만 허용한다. 소득·재산은 원값 대신 기준 대비 결과만 전달한다. 전체 profile, 내부 규칙식, 다른 사용자 정보는 제외한다.

## 9. 부족 정보와 reason code

`missing_fields.reason_code`는 해당 조건의 UNKNOWN reason code를 쓴다.

| condition_id | PASS | FAIL | UNKNOWN |
| --- | --- | --- | --- |
| `AGE` | `POLICY_AGE_WITHIN_RANGE`, `POLICY_AGE_EXTENDED_BY_MILITARY` | `POLICY_AGE_OUT_OF_RANGE` | `POLICY_AGE_UNKNOWN`, `POLICY_MILITARY_SERVICE_UNKNOWN` |
| `RESIDENCE_REGION` | `POLICY_REGION_MATCHED` | `POLICY_REGION_NOT_MATCHED` | `POLICY_REGION_UNKNOWN` |
| `LIVING_INDEPENDENTLY` | `POLICY_LIVING_INDEPENDENTLY` | `POLICY_LIVING_WITH_PARENTS` | `POLICY_LIVING_ARRANGEMENT_UNKNOWN` |
| `HOUSEHOLD_TYPE` | `POLICY_HOUSEHOLD_TYPE_SINGLE`, `POLICY_HOUSEHOLD_TYPE_NEWLYWED`, `POLICY_HOUSEHOLD_TYPE_SINGLE_PARENT` | `POLICY_HOUSEHOLD_TYPE_NOT_MATCHED` | `POLICY_HOUSEHOLD_TYPE_UNKNOWN` |
| `TENURE` | `POLICY_TENURE_MONTHLY_RENT` | `POLICY_TENURE_JEONSE` | `POLICY_TENURE_UNKNOWN` |
| `PUBLIC_RENTAL` | `POLICY_NOT_PUBLIC_RENTAL` | `POLICY_PUBLIC_RENTAL_RESIDENT` | `POLICY_PUBLIC_RENTAL_UNKNOWN` |
| `RENT_LIMIT` | `POLICY_RENT_WITHIN_LIMIT`, `POLICY_RENT_WITHIN_CONVERTED_LIMIT` | `POLICY_RENT_LIMIT_EXCEEDED` | `POLICY_RENT_UNKNOWN` |
| `LANDLORD_RELATION` | `POLICY_LANDLORD_NOT_RELATED` | `POLICY_LANDLORD_RELATED` | `POLICY_LANDLORD_UNKNOWN` |
| `CONTRACT_HOLDER` | `POLICY_CONTRACT_HOLDER_SELF`, `POLICY_CONTRACT_HOLDER_RELATIVE_ALLOWED` | `POLICY_CONTRACT_HOLDER_NOT_ALLOWED` | `POLICY_CONTRACT_HOLDER_UNKNOWN` |
| `HOME_OWNERSHIP` | `POLICY_NO_HOME` | `POLICY_HOME_OWNED` | `POLICY_HOME_OWNERSHIP_UNKNOWN` |
| `INCOME` | `POLICY_INCOME_WITHIN_RANGE` | `POLICY_INCOME_ABOVE_MAX`, `POLICY_INCOME_BELOW_MIN` | `POLICY_INCOME_UNKNOWN` |
| `ASSET` | `POLICY_ASSET_WITHIN_LIMIT` | `POLICY_ASSET_LIMIT_EXCEEDED` | `POLICY_ASSET_UNKNOWN` |
| `CAR_VALUE` | `POLICY_CAR_WITHIN_LIMIT` | `POLICY_CAR_LIMIT_EXCEEDED` | `POLICY_CAR_UNKNOWN` |
| `ORIGIN_HOUSEHOLD` | `POLICY_ORIGIN_EXEMPT`, `POLICY_ORIGIN_WITHIN_LIMIT` | `POLICY_ORIGIN_LIMIT_EXCEEDED` | `POLICY_ORIGIN_UNKNOWN`, `POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL` |
| `BASIC_LIVELIHOOD` | `POLICY_NOT_BASIC_LIVELIHOOD` | `POLICY_BASIC_LIVELIHOOD_RECIPIENT` | `POLICY_BASIC_LIVELIHOOD_UNKNOWN` |
| `DUPLICATE_BENEFIT` | `POLICY_NO_DUPLICATE_BENEFIT` | `POLICY_DUPLICATE_BENEFIT`, `POLICY_PAST_BENEFIT_LIMIT` | `POLICY_BENEFIT_HISTORY_UNKNOWN` |

- `POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL`(결정): 국토부 원가구 면제 ④(30세 미만 미혼, 청년가구 소득이 중위 50% 이상)는 시·군·구청장 인정이 필요하다. 그래서 PASS로 두지 않고 UNKNOWN으로 판정하고, 원가구 정보를 받으면 원가구 기준으로 다시 판정한다.
- `POLICY_CONTRACT_HOLDER_RELATIVE_ALLOWED`: 국토부만. 2촌 이내 친족 명의 계약은 거주 사실을 입증하면 가능하므로 PASS와 안내를 함께 준다.

## 10. 오류와 실행 정책

| kind | code | retryable | 조건 |
| --- | --- | --- | --- |
| INPUT | `INVALID_INPUT` | 아니요 | 타입·범위·조합 오류 |
| NOT_FOUND | `POLICY_RULE_NOT_FOUND` | 아니요 | 요청 정책 규칙 없음 |
| INPUT | `POLICY_EMPTY_OVERRIDES` | 아니요 | What-if `overrides`가 빈 객체 |
| INPUT | `POLICY_INVALID_OVERRIDE_PATH` | 아니요 | 가정할 수 없는 경로. `detail.paths`에 경로만 |
| INPUT | `POLICY_INVALID_OVERRIDE_VALUE` | 아니요 | 가정값 타입·범위 오류. `detail.paths`에 경로만(값은 넣지 않음) |
| INTERNAL | `INTERNAL_ERROR` | 아니요 | 예상하지 못한 오류 |

- 부족 정보는 오류가 아니라 `NEED_MORE_INFO` 결과다.
- v0.2 판정은 외부 API를 호출하지 않으므로 v0.1의 `EXTERNAL_API_ERROR`는 뺐다.

## 11. 개인정보와 로그

| 위치 | 포함 | 제외 |
| --- | --- | --- |
| Request | 판정에 필요한 값 | 프로필 전체·user_id |
| ToolResult | 판정·근거·필요한 실제값 | 불필요한 개인정보 |
| Card | 상태·사유·지원 정보 | 소득·재산 원값 |
| LLM | 결과·구간·missing fields | 원본 민감정보 |
| log | ID·상태·버전·시간 | 입력 원값·전체 결과 원문 |

## 12. 예시(M1 목업)와 검수 기준

M1 얇은 연결에서 판정 Tool 스텁은 아래 값을 그대로 반환한다. 아래는 합성 예시다.

입력(state `conditions`): 1998-05-01생, 미혼, 무자녀, 부모와 따로 거주, 청년가구 1명, 세전 월소득 200만 원, 피부양자 아님, 일반재산 1,500만 원, 차량 없음, 무주택. 서울 관악구(11620) 월세, 보증금 1,000만 원 / 월세 50만 원 / 관리비 7만 원, 단독 계약, 본인 명의, 임대인 관계 없음, 공공임대 아님, 수급 아님, 받는 사업 없음.

결과: 서울시는 `ELIGIBLE`이다. 국토부는 소득평가액 140만 원(200만 원의 70%)이 청년가구 기준(1인 1,538,543원) 이하라서 소득은 PASS다. 하지만 30세 미만 미혼이고 소득이 중위 50%(1,282,119원) 이상이라 원가구 면제 ④에 해당해 `NEED_MORE_INFO`가 된다.

```json
{
  "status": "NEED_MORE_INFO",
  "data": {
    "policies": [
      {
        "policy_id": "MOLIT_YOUTH_MONTHLY_RENT",
        "policy_name": "국토부 청년월세 지원",
        "eligibility_status": "NEED_MORE_INFO",
        "conditions": [
          {"condition_id": "AGE", "result": "PASS", "reason_code": "POLICY_AGE_WITHIN_RANGE", "required_paths": ["conditions.person.birthDate"], "criterion_text": "1991~2007년생(19~34세)", "safe_actual": "1998년생", "source": {"title": "청년월세 지원사업 매뉴얼(2026.3)", "page": 27}},
          {"condition_id": "INCOME", "result": "PASS", "reason_code": "POLICY_INCOME_WITHIN_RANGE", "required_paths": ["conditions.household.size", "conditions.income.householdMonthlyKrw"], "criterion_text": "청년가구 소득평가액 기준 중위소득 60% 이하", "safe_actual": "기준 이하", "source": {"title": "청년월세 지원사업 매뉴얼(2026.3)", "page": 52}},
          {"condition_id": "ORIGIN_HOUSEHOLD", "result": "UNKNOWN", "reason_code": "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL", "required_paths": ["conditions.originHousehold.size", "conditions.originHousehold.monthlyIncomeKrw", "conditions.originHousehold.totalAssetsKrw"], "criterion_text": "원가구 기준 중위소득 100% 이하, 재산 4.7억 원 이하(면제 대상 제외)", "safe_actual": null, "source": {"title": "청년월세 지원사업 매뉴얼(2026.3)", "page": 33}}
        ],
        "benefit": null,
        "notices": [
          {"code": "ORIGIN_EXEMPTION_LOCAL_APPROVAL", "severity": "INFO", "safe_message": "부모와 생계를 달리한다고 시·군·구청이 인정하면 부모 소득을 보지 않아요. 부모 소득·재산을 알려 주면 바로 판정할 수 있어요."},
          {"code": "RULE_YEAR_2026", "severity": "INFO", "safe_message": "2026년 기준 판정이에요. 2027년 공고에서 기준이 바뀔 수 있어요."}
        ],
        "apply": {"apply_url": "https://www.bokjiro.go.kr", "application_status": "CLOSED", "period_text": "2026.3.30~5.29 (마감)"},
        "rule_version": "policy-rules-2026.1",
        "what_if_changes": null
      },
      {
        "policy_id": "SEOUL_YOUTH_MONTHLY_RENT",
        "policy_name": "서울시 청년월세 지원",
        "eligibility_status": "ELIGIBLE",
        "conditions": [
          {"condition_id": "AGE", "result": "PASS", "reason_code": "POLICY_AGE_WITHIN_RANGE", "required_paths": ["conditions.person.birthDate"], "criterion_text": "1986~2007년생(19~39세)", "safe_actual": "1998년생", "source": {"title": "서울특별시 공고 제2026-1440호", "page": 4}},
          {"condition_id": "RENT_LIMIT", "result": "PASS", "reason_code": "POLICY_RENT_WITHIN_LIMIT", "required_paths": ["conditions.lease.depositKrw", "conditions.lease.monthlyRentKrw"], "criterion_text": "보증금 8천만 원 이하이면서 월세 60만 원 이하", "safe_actual": "보증금 1,000만 원 / 월세 50만 원", "source": {"title": "서울특별시 공고 제2026-1440호", "page": 4}},
          {"condition_id": "INCOME", "result": "PASS", "reason_code": "POLICY_INCOME_WITHIN_RANGE", "required_paths": ["conditions.income.healthInsuranceDependent", "conditions.income.insuredHouseholdSize", "conditions.income.insuredHouseholdMonthlyKrw"], "criterion_text": "기준 중위소득 48% 초과 150% 이하", "safe_actual": "기준 범위 안", "source": {"title": "서울특별시 공고 제2026-1440호", "page": 5}}
        ],
        "benefit": {"monthly_amount_krw": 200000, "max_months": 12, "total_max_krw": 2400000, "deduction_krw": 0, "calculation_code": "SEOUL_RENT_SUPPORT_V1"},
        "notices": [
          {"code": "SEOUL_LOTTERY", "severity": "INFO", "safe_message": "자격을 충족해도 선정 인원보다 신청자가 많으면 추첨으로 정해요."},
          {"code": "NO_CONCURRENT_MOLIT_SEOUL", "severity": "WARNING", "safe_message": "국토부 청년월세와 동시에 받을 수 없어요."},
          {"code": "RULE_YEAR_2026", "severity": "INFO", "safe_message": "2026년 기준 판정이에요. 2027년 공고에서 기준이 바뀔 수 있어요."}
        ],
        "apply": {"apply_url": "https://housing.seoul.go.kr", "application_status": "CLOSED", "period_text": "2026.5.6~5.19 (마감)"},
        "rule_version": "policy-rules-2026.1",
        "what_if_changes": null
      }
    ],
    "cost_comparisons": [
      {"policy_id": "SEOUL_YOUTH_MONTHLY_RENT", "before_monthly_krw": 570000, "after_monthly_krw": 370000, "monthly_support_krw": 200000, "support_months": 12, "calculation_code": "HOUSING_COST_COMPARE_V1", "is_estimate": true}
    ]
  },
  "missing_fields": [
    {"path": "conditions.originHousehold.size", "reason_code": "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL", "required_by": ["MOLIT_YOUTH_MONTHLY_RENT"]},
    {"path": "conditions.originHousehold.monthlyIncomeKrw", "reason_code": "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL", "required_by": ["MOLIT_YOUTH_MONTHLY_RENT"]},
    {"path": "conditions.originHousehold.totalAssetsKrw", "reason_code": "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL", "required_by": ["MOLIT_YOUTH_MONTHLY_RENT"]}
  ],
  "warnings": [],
  "assumptions": [
    {"path": "conditions.income.insuredHouseholdSize", "value": 1, "reason_code": "ADAPTER_DERIVED_SINGLE_INSURED"}
  ],
  "basis": {
    "evaluation_date": "2026-12-18",
    "sources": [
      {"title": "청년월세 지원사업 매뉴얼(2026.3)", "url": "https://www.bokjiro.go.kr"},
      {"title": "서울특별시 공고 제2026-1440호 2026년 서울시 청년월세지원 모집 공고", "url": "https://housing.seoul.go.kr", "as_of_date": "2026-04-30"}
    ],
    "calculation_codes": ["SEOUL_RENT_SUPPORT_V1", "HOUSING_COST_COMPARE_V1"]
  },
  "rule_version": "policy-rules-2026.1",
  "data_version": "NOT_APPLICABLE"
}
```

예시는 길이를 줄이려고 조건과 안내 일부만 적었다. 실제 결과는 정책마다 6.2절 표의 조건 전체와 설계서 6절의 해당 안내를 모두 담는다.

같은 결과의 Card DTO:

```json
{
  "type": "PolicyResultCard",
  "schemaVersion": 1,
  "resultId": "res_01JEXAMPLE",
  "props": {
    "policies": [
      {
        "policyId": "MOLIT_YOUTH_MONTHLY_RENT",
        "policyName": "국토부 청년월세 지원",
        "status": "NEED_MORE_INFO",
        "conditions": [
          {"conditionId": "ORIGIN_HOUSEHOLD", "result": "UNKNOWN", "reasonCode": "POLICY_ORIGIN_EXEMPTION_NEEDS_LOCAL_APPROVAL", "criterionText": "원가구 기준 중위소득 100% 이하, 재산 4.7억 원 이하(면제 대상 제외)", "safeActual": null, "source": {"title": "청년월세 지원사업 매뉴얼(2026.3)", "page": 33}}
        ],
        "benefit": null,
        "costComparison": null,
        "notices": [{"code": "ORIGIN_EXEMPTION_LOCAL_APPROVAL", "severity": "INFO", "message": "부모와 생계를 달리한다고 시·군·구청이 인정하면 부모 소득을 보지 않아요. 부모 소득·재산을 알려 주면 바로 판정할 수 있어요."}],
        "apply": {"url": "https://www.bokjiro.go.kr", "applicationStatus": "CLOSED", "periodText": "2026.3.30~5.29 (마감)"}
      },
      {
        "policyId": "SEOUL_YOUTH_MONTHLY_RENT",
        "policyName": "서울시 청년월세 지원",
        "status": "ELIGIBLE",
        "conditions": [
          {"conditionId": "INCOME", "result": "PASS", "reasonCode": "POLICY_INCOME_WITHIN_RANGE", "criterionText": "기준 중위소득 48% 초과 150% 이하", "safeActual": "기준 범위 안", "source": {"title": "서울특별시 공고 제2026-1440호", "page": 5}}
        ],
        "benefit": {"monthlyAmountKrw": 200000, "maxMonths": 12, "totalMaxKrw": 2400000},
        "costComparison": {"beforeMonthlyKrw": 570000, "afterMonthlyKrw": 370000, "monthlySupportKrw": 200000},
        "notices": [{"code": "SEOUL_LOTTERY", "severity": "INFO", "message": "자격을 충족해도 선정 인원보다 신청자가 많으면 추첨으로 정해요."}],
        "apply": {"url": "https://housing.seoul.go.kr", "applicationStatus": "CLOSED", "periodText": "2026.5.6~5.19 (마감)"}
      }
    ],
    "missingFields": [
      {"path": "conditions.originHousehold.monthlyIncomeKrw", "label": "부모 포함 가구 월소득", "requiredBy": ["MOLIT_YOUTH_MONTHLY_RENT"]}
    ],
    "ruleVersion": "policy-rules-2026.1",
    "evaluationDate": "2026-12-18"
  },
  "fallbackText": "국토부 청년월세 지원: 추가 확인 필요(추가 정보: 부모 포함 가구원 수, 부모 포함 가구 월소득, 부모 포함 가구 재산) / 서울시 청년월세 지원: 자격 충족 가능(월 최대 200,000원)"
}
```

검수 기준:

- [ ] 정답 입력 기준 규칙 테스트 100%(설계서 7절 경계값)
- [ ] FAIL/UNKNOWN/PASS 집계 경계
- [ ] 동일 rule version의 근거 일치
- [x] What-if가 state를 변경하지 않음 (`tests/domains/policy/test_what_if.py`)
- [ ] 중복 수혜 규칙
- [x] 관리비 포함 주거비 계산 (`test_engine.py` case 25~27, `test_housing_cost.py`)
- [ ] 소득·재산 원값 LLM·Card 제외
- [ ] 판정에 영향 없는 필드를 `missing_fields`에 넣지 않음
- [ ] SH 청년 매입임대·청년안심주택 추가(M1 이후)

## 13. 변경 이력

| 변경일 | 버전 | 변경 내용 | 작성자 / 승인자 |
| --- | --- | --- | --- |
| 2026-12-17 | v0.1 | 기존 용현 명세를 v2.1 기준으로 재구성한 초안 | 소민 / - |
| 2026-12-18 | v0.2 | 국토부·서울시 청년월세 기준으로 입력 필드(state 경로)·조건 ID·reason code·출력 모델·Card DTO·M1 목업 확정 제안. SH·안심주택은 M1 이후 | 용현 / - |
| 2026-12-31 | v0.3 | What-if(6.4절: `overrides`, `WhatIfChange`, 경고·오류 코드) 추가(ai #55). 주거비 비교 범위(공공임대·대출 이자 제외) 명시(ai #56) | 용현 / - |
