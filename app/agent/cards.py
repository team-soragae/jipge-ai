"""Card Adapter (M1). (Part: 에이전트 / 담당: 소민)

ToolResult(snake_case)로 카드 type·schemaVersion·props·fallbackText(camelCase)를 만든다.
LLM을 쓰지 않는다. 같은 입력이면 항상 같은 카드가 나온다(D-34, NFR-014).
componentId·resultId·supersedes는 여기서 만들지 않는다. 턴을 실행하는 쪽(Runtime)이 붙인다.

카드에 넣을 필드는 하나씩 적는다(allowlist, 공통 계약 7.1절).
적지 않은 필드(내부 점수 등)는 ToolResult에 있어도 카드로 나가지 않는다.
"""

from typing import Any


def _estimate_range_props(estimate: dict[str, Any] | None) -> dict[str, Any] | None:
    """구 단위로 추정한 시세의 25~75 백분위 범위. 동 시세면 null이다."""
    if estimate is None:
        return None
    return {
        "depositP25Krw": estimate["deposit_p25_krw"],
        "depositP75Krw": estimate["deposit_p75_krw"],
        "monthlyRentP25Krw": estimate["monthly_rent_p25_krw"],
        "monthlyRentP75Krw": estimate["monthly_rent_p75_krw"],
    }


# 지역 카드: docs/tools/housing_recommend_regions.md 7절
# 라벨은 fallbackText에만 쓴다. 화면 문구는 React가 정한다.
STRENGTH_LABELS = {
    "COMMUTE": "통근",
    "COST": "비용",
    "SAFETY": "안전",
    "CONVENIENCE": "편의시설",
    "PARK": "공원",
}
# 거래 유형을 하나만 골랐거나 NOT_COMPARABLE이면 라벨이 없어 문장에서 뺀다
TYPE_ADVICE_LABELS = {
    "MARKET_JEONSE": "전세 유리",
    "MARKET_MONTHLY": "월세 유리",
    "SIMILAR": "전월세 비슷",
    "ONLY_JEONSE_FITS": "전세만 예산 내",
    "ONLY_MONTHLY_FITS": "월세만 예산 내",
}
AREA_BAND_LABELS = {
    "UNDER_20": "20㎡ 이하",
    "A20_40": "20~40㎡",
    "A40_60": "40~60㎡",
    "OVER_60": "60㎡ 초과",
}
BUILDING_TYPE_LABELS = {
    "APT": "아파트",
    "ROW_HOUSE": "연립·다세대",
    "OFFICETEL": "오피스텔",
    "DETACHED": "단독·다가구",
}
MAX_FALLBACK_REGIONS = 5  # fallbackText에 적는 지역은 최대 5개 (7절 템플릿)


def _region_props(region: dict[str, Any]) -> dict[str, Any]:
    """추천 지역 하나를 카드용 camelCase dict로 옮긴다. 값은 바꾸지 않는다."""
    advice = region["type_advice"]
    return {
        "rank": region["rank"],
        "bjdCode": region["bjd_code"],
        "sigunguCode": region["sigungu_code"],
        "sigunguName": region["sigungu_name"],
        "dongName": region["dong_name"],
        "commuteMinutes": region["commute_minutes"],
        "marketPrices": [
            {
                "rentType": price["rent_type"],
                "depositKrw": price["deposit_krw"],
                "monthlyRentKrw": price["monthly_rent_krw"],
                "priceBasis": price["price_basis"],
                "sampleCount": price["sample_count"],
                "estimateRange": _estimate_range_props(price["estimate_range"]),
            }
            for price in region["market_prices"]
        ],
        # 전환율·금리는 실제로 비교했을 때(MARKET_*, SIMILAR)만 값이 있다 (D-27)
        "typeAdvice": {
            "recommendedType": advice["recommended_type"],
            "reasonCode": advice["reason_code"],
            "conversionRate": advice.get("conversion_rate"),
            "baseRate": advice.get("base_rate"),
            "baseMonth": advice.get("base_month"),
        },
        "strengthFactors": region["strength_factors"],
    }


def _work_location_props(location: dict[str, Any] | None) -> dict[str, Any] | None:
    """통근 기준 이름표("강남역"). 사용자가 말한 원문이 아니라 찾은 역·동 이름이다."""
    if location is None:
        return None
    return {"kind": location["kind"], "label": location["label"]}


def _region_fallback(region: dict[str, Any]) -> str:
    """지역 하나의 요약. 예: 동대문구 청량리동(예상 통근 31분, 강점 통근·비용, 월세 유리)"""
    parts = [f"예상 통근 {region['commute_minutes']}분"]
    strengths = [STRENGTH_LABELS.get(f, f) for f in region["strength_factors"]]
    if strengths:
        parts.append(f"강점 {'·'.join(strengths)}")
    advice = TYPE_ADVICE_LABELS.get(region["type_advice"]["reason_code"] or "")
    if advice:
        parts.append(advice)
    return f"{region['sigungu_name']} {region['dong_name']}({', '.join(parts)})"


def _krw_label(won: int) -> str:
    """금액을 읽기 쉽게. 550000 → 55만원, 110000000 → 1억 1,000만원."""
    if won % 10_000:
        return f"{won:,}원"
    eok, man = divmod(won // 10_000, 10_000)
    if eok and man:
        return f"{eok}억 {man:,}만원"
    if eok:
        return f"{eok}억원"
    return f"{man:,}만원"


def _relax_fallback(suggestion: dict[str, Any]) -> str | None:
    """완화 제안 하나의 문장. 모르는 경로면 None(문장에서 뺀다).

    면적·유형 제안은 바꾼 뒤의 전체 목록만 오므로 "~로 넓히면"으로 쓴다.
    """
    path, value, count = suggestion["path"], suggestion["value"], suggestion["region_count"]
    if path == "conditions.commute.maxMinutes":
        condition = f"최대 통근 {value}분이면"
    elif path == "conditions.housing.areaBands":
        condition = f"면적을 {'·'.join(AREA_BAND_LABELS.get(v, v) for v in value)}로 넓히면"
    elif path == "conditions.housing.buildingTypes":
        if set(value) >= set(BUILDING_TYPE_LABELS):
            condition = "주택 유형을 전체로 넓히면"
        else:
            labels = "·".join(BUILDING_TYPE_LABELS.get(v, v) for v in value)
            condition = f"주택 유형을 {labels}로 넓히면"
    elif path == "conditions.budget.monthlyRentMaxKrw":
        condition = f"월세 상한 {_krw_label(value)}이면"
    elif path == "conditions.budget.depositMaxKrw":
        condition = f"보증금 상한 {_krw_label(value)}이면"
    else:
        return None
    return f"{condition} {count}곳"


def describe_relax(relax: list[dict[str, Any]]) -> str | None:
    """조건 완화 제안을 한 줄로 적는다. 적을 제안이 없으면 None. 답변 문장에도 쓴다."""
    phrases = [text for text in map(_relax_fallback, relax) if text]
    return f"바꿔 볼 조건: {' / '.join(phrases)}" if phrases else None


def _region_card_fallback(regions: list[dict[str, Any]], relax: list[dict[str, Any]]) -> str:
    """7절 fallbackText 템플릿. 사용자 주소와 예산 원값은 넣지 않는다(공통 계약 7.1)."""
    if regions:
        items = " / ".join(
            f"{i}. {_region_fallback(region)}"
            for i, region in enumerate(regions[:MAX_FALLBACK_REGIONS], start=1)
        )
        return f"추천 동네 {len(regions)}곳: {items}"
    suggestions = describe_relax(relax)
    if suggestions:
        return f"조건에 맞는 동네가 없어요. {suggestions}"
    return "조건에 맞는 동네를 찾지 못했어요. 예산이나 통근 조건을 바꿔 다시 찾아 주세요."


def build_region_card(result: dict[str, Any]) -> dict[str, Any]:
    """housing_recommend_regions ToolResult로 RegionRecommendationCard를 만든다.

    결과가 없으면 regions가 빈 목록이고, 조건 완화 제안을 relaxSuggestions에 넣는다.
    제안 버튼은 path·value로 conditions.update payload를 만들어 보낸다(Agent 인터페이스 명세 3.2).
    """
    data = result["data"]
    regions = data["regions"]
    relax = data["relax_suggestions"]
    props = {
        "regions": [_region_props(region) for region in regions],
        "relaxSuggestions": [
            {"path": s["path"], "value": s["value"], "regionCount": s["region_count"]}
            for s in relax
        ],
        "workLocation": _work_location_props(data.get("work_location")),
        "evaluationDate": result["basis"]["evaluation_date"],
    }

    return {
        "type": "RegionRecommendationCard",
        "schemaVersion": 1,
        "props": props,
        "fallbackText": _region_card_fallback(regions, relax),
    }


# 정책 카드: docs/tools/policy_judge_eligibility.md 7절
# 상태 라벨은 fallbackText에만 쓴다. 화면 문구는 React가 정한다.
POLICY_STATUS_LABELS = {
    "ELIGIBLE": "자격 충족 가능",
    "NEED_MORE_INFO": "추가 확인 필요",
    "INELIGIBLE": "자격 미충족",
    "NOT_SUPPORTED": "판정 미지원",
}

# 입력 카드·fallbackText에 쓰는 state 경로의 한국어 이름. 명세 4절 입력 표의 경로를 모두 적는다
FIELD_LABELS = {
    "conditions.person.birthDate": "생년월일",
    "conditions.person.livesWithParents": "부모님과 함께 사는지",
    "conditions.person.maritalStatus": "혼인 상태",
    "conditions.person.hasChildren": "자녀가 있는지",
    "conditions.person.spouseBirthDate": "배우자 생년월일",
    "conditions.person.militaryServiceMonths": "군 복무 기간",
    "conditions.household.size": "가구원 수(부모 제외)",
    "conditions.income.householdMonthlyKrw": "월 소득(세전)",
    "conditions.income.healthInsuranceDependent": "건강보험 피부양자인지",
    "conditions.income.insuredHouseholdSize": "건강보험 기준 가구원 수",
    "conditions.income.insuredHouseholdMonthlyKrw": "건강보험 기준 월 소득",
    "conditions.asset.generalKrw": "재산(보증금 포함, 자동차 제외)",
    "conditions.asset.carValueKrw": "자동차 가액",
    "conditions.asset.depositLoanKrw": "보증금 대출 잔액",
    "conditions.asset.ownsHome": "주택을 가지고 있는지",
    "conditions.asset.ownsResidentialOfficetel": "주거용 오피스텔을 가지고 있는지",
    "conditions.lease.sigunguCode": "지금 사는 구",
    "conditions.lease.tenureType": "지금 집이 전세인지 월세인지",
    "conditions.lease.isPublicRental": "공공임대에 사는지",
    "conditions.lease.depositKrw": "지금 집 보증금",
    "conditions.lease.monthlyRentKrw": "지금 집 월세(관리비 제외)",
    "conditions.lease.maintenanceFeeKrw": "지금 집 관리비",
    "conditions.lease.coTenantCount": "공동임차인 수",
    "conditions.lease.landlordRelation": "집주인과의 관계",
    "conditions.lease.contractHolder": "계약서의 임차인",
    "conditions.benefit.basicLivelihoodRecipient": "기초생활수급자인지",
    "conditions.benefit.housingBenefitRentKrw": "주거급여 월세 지원액",
    "conditions.benefit.seoulHousingVoucherKrw": "서울형 주택바우처 금액",
    "conditions.benefit.currentPrograms": "지금 받는 월세 지원",
    "conditions.benefit.pastPrograms": "예전에 받은 월세 지원",
    "conditions.originHousehold.size": "부모 포함 가구원 수",
    "conditions.originHousehold.monthlyIncomeKrw": "부모 포함 가구 월소득",
    "conditions.originHousehold.totalAssetsKrw": "부모 포함 가구 재산",
}

MAX_FALLBACK_FIELDS = 3  # fallbackText에 적는 추가 정보 이름은 최대 3개 (7절 템플릿)


def _policy_props(policy: dict[str, Any], cost_comparisons: list[dict[str, Any]]) -> dict[str, Any]:
    """정책 하나를 카드용 dict로 옮긴다. 소득·재산 원값과 required_paths는 넣지 않는다."""
    benefit = policy["benefit"]
    # 주거비 비교는 정책마다 하나. 같은 policy_id를 찾고 없으면 null
    comparison = next((c for c in cost_comparisons if c["policy_id"] == policy["policy_id"]), None)
    return {
        "policyId": policy["policy_id"],
        "policyName": policy["policy_name"],
        "status": policy["eligibility_status"],
        "conditions": [
            {
                "conditionId": condition["condition_id"],
                "result": condition["result"],
                "reasonCode": condition["reason_code"],
                "criterionText": condition["criterion_text"],
                "safeActual": condition["safe_actual"],
                "source": {
                    "title": condition["source"]["title"],
                    "page": condition["source"].get("page"),
                },
            }
            for condition in policy["conditions"]
        ],
        "benefit": None
        if benefit is None
        else {
            "monthlyAmountKrw": benefit["monthly_amount_krw"],
            "maxMonths": benefit["max_months"],
            "totalMaxKrw": benefit["total_max_krw"],
        },
        "costComparison": None
        if comparison is None
        else {
            "beforeMonthlyKrw": comparison["before_monthly_krw"],
            "afterMonthlyKrw": comparison["after_monthly_krw"],
            "monthlySupportKrw": comparison["monthly_support_krw"],
        },
        "notices": [
            {
                "code": notice["code"],
                "severity": notice["severity"],
                "message": notice["safe_message"],
            }
            for notice in policy["notices"]
        ],
        "apply": {
            "url": policy["apply"]["apply_url"],
            "applicationStatus": policy["apply"]["application_status"],
            "periodText": policy["apply"]["period_text"],
        },
    }


def _policy_fallback(policy: dict[str, Any], missing_fields: list[dict[str, Any]]) -> str:
    """정책 하나의 요약 문장. 예: 서울시 청년월세 지원: 자격 충족 가능(월 최대 200,000원)"""
    text = f"{policy['policy_name']}: {POLICY_STATUS_LABELS[policy['eligibility_status']]}"
    labels = [
        FIELD_LABELS.get(field["path"], field["path"])
        for field in missing_fields
        if policy["policy_id"] in field["required_by"]
    ]
    if labels:
        return f"{text}(추가 정보: {', '.join(labels[:MAX_FALLBACK_FIELDS])})"
    if policy["benefit"] is not None:
        return f"{text}(월 최대 {policy['benefit']['monthly_amount_krw']:,}원)"
    return text


def _merge_missing_fields(missing_fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """같은 조건은 한 번만 묻는다. Tool은 정책마다 이유가 다르면 같은 경로를 두 번 준다."""
    merged: dict[str, list[str]] = {}
    for field in missing_fields:
        owners = merged.setdefault(field["path"], [])
        owners.extend(policy for policy in field["required_by"] if policy not in owners)
    return [{"path": path, "required_by": owners} for path, owners in merged.items()]


def build_policy_card(result: dict[str, Any]) -> dict[str, Any]:
    """policy_judge_eligibility ToolResult로 PolicyResultCard를 만든다."""
    data = result["data"]
    missing_fields = _merge_missing_fields(result["missing_fields"])
    props = {
        "policies": [
            _policy_props(policy, data["cost_comparisons"]) for policy in data["policies"]
        ],
        "missingFields": [
            {
                "path": field["path"],
                "label": FIELD_LABELS.get(field["path"], field["path"]),
                "requiredBy": field["required_by"],
            }
            for field in missing_fields
        ],
        "ruleVersion": result["rule_version"],
        "evaluationDate": result["basis"]["evaluation_date"],
    }
    fallback_text = " / ".join(
        _policy_fallback(policy, missing_fields) for policy in data["policies"]
    )

    return {
        "type": "PolicyResultCard",
        "schemaVersion": 1,
        "props": props,
        "fallbackText": fallback_text,
    }


# 공고 카드: docs/tools/policy_search_notices.md 7절
# [확인] 필드 이름은 화면(jipge-frontend cardProps.ts NoticeItem)의 제안을 따른다. 용현과 확정한다
# 상태 라벨은 fallbackText에만 쓴다. 화면 문구는 React가 정한다.
NOTICE_STATUS_LABELS = {
    "UPCOMING": "접수 예정",
    "OPEN": "모집 중",
    "CLOSED": "접수 마감",
    "ALWAYS_OPEN": "상시 모집",
}
MAX_FALLBACK_NOTICES = 3
MAX_FALLBACK_TITLE = 60  # 공고명은 200자까지 올 수 있다. fallbackText는 500자 이내다


def _month_text(month: str | None) -> str | None:
    """2027-12 → 2027년 12월. 없으면 None."""
    if month is None:
        return None
    year, number = month.split("-")
    return f"{year}년 {int(number)}월"


def _notice_props(notice: dict[str, Any]) -> dict[str, Any]:
    """공고 하나를 카드용 camelCase dict로 옮긴다. 값은 바꾸지 않고 예상 시기만 읽기 쉽게 쓴다."""
    return {
        "noticeId": notice["notice_id"],
        "policyId": notice["policy_id"],
        "title": notice["title"],
        "sigunguCode": notice["sigungu_code"],  # 서울 전체 공고면 null
        "applyStartDate": notice["apply_start"],
        "applyEndDate": notice["apply_end"],
        "status": notice["apply_status"],
        "isPrevious": notice["is_previous"],
        "nextExpectedText": _month_text(notice["expected_next_month"]),
        "url": notice["url"],
    }


def _notice_fallback(notice: dict[str, Any]) -> str:
    """공고 하나의 요약. 예: 2026년 3차 행복주택(서울 전체, 접수 예정, 2027-01-11~2027-01-13)"""
    parts = [notice["district"] or "서울 전체", NOTICE_STATUS_LABELS[notice["apply_status"]]]
    if notice["apply_start"] or notice["apply_end"]:
        parts.append(f"{notice['apply_start'] or ''}~{notice['apply_end'] or ''}")
    if notice["is_previous"]:
        parts.append("이전 공고")
    return f"{notice['title'][:MAX_FALLBACK_TITLE]}({', '.join(parts)})"


def build_notice_card(result: dict[str, Any]) -> dict[str, Any]:
    """policy_search_notices(LIST_NOTICES) ToolResult로 NoticeListCard를 만든다."""
    notices = result["data"]["notices"]
    if notices:
        items = " / ".join(_notice_fallback(notice) for notice in notices[:MAX_FALLBACK_NOTICES])
        fallback_text = f"공고 {len(notices)}건: {items}"
    else:
        fallback_text = "조건에 맞는 공고를 찾지 못했어요."

    return {
        "type": "NoticeListCard",
        "schemaVersion": 1,
        "props": {
            "notices": [_notice_props(notice) for notice in notices],
            "evaluationDate": result["basis"]["evaluation_date"],
        },
        "fallbackText": fallback_text,
    }


def build_risk_input_card() -> dict[str, Any]:
    """위험분석 입력 카드(RiskReviewCard). 업로드부터 "분석 진행"까지 이 카드 안에서 한다.

    서류를 올리기 전이라 값이 모두 비어 있다. 카드는 대화에 계속 남으므로 주소나 등기부 값은
    props와 fallbackText에 넣지 않는다(Agent 인터페이스 명세 6.3절).
    """
    return {
        "type": "RiskReviewCard",
        "schemaVersion": 1,
        # [확인] 올리기 전의 status는 명세에 없다. 화면은 props를 쓰지 않는다
        "props": {"documentId": None, "status": None, "expiresAt": None},
        "fallbackText": "등기부 위험분석 입력 카드: 주소와 보증금을 입력하고 등기부를 올려 주세요.",
    }
