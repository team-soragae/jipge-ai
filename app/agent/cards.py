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


def _region_props(region: dict[str, Any]) -> dict[str, Any]:
    """추천 지역 하나를 카드용 camelCase dict로 옮긴다. 값은 바꾸지 않는다."""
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
        "typeAdvice": {
            "recommendedType": region["type_advice"]["recommended_type"],
            "reasonCode": region["type_advice"]["reason_code"],
        },
        "strengthFactors": region["strength_factors"],
    }


def build_region_card(result: dict[str, Any]) -> dict[str, Any]:
    """housing_recommend_regions ToolResult로 RegionRecommendationCard를 만든다.

    props 필드와 fallbackText 문장은 임시다(지역추천 명세 7절 [담당자 확인 필요]).
    """
    regions = result["data"]["regions"]
    props = {
        "regions": [_region_props(region) for region in regions],
        "relaxSuggestions": result["data"]["relax_suggestions"],
        "evaluationDate": result["basis"]["evaluation_date"],
    }

    # TODO: 결과 없음(regions가 빈 목록)일 때 완화 제안 문장. M1 목업은 항상 결과가 있다
    first = regions[0]
    fallback_text = (
        f"추천 지역 {len(regions)}곳: 1위 {first['sigungu_name']} {first['dong_name']}"
        f"(통근 {first['commute_minutes']}분)"
    )

    return {
        "type": "RegionRecommendationCard",
        "schemaVersion": 1,
        "props": props,
        "fallbackText": fallback_text,
    }


# 정책 카드: docs/tools/policy_judge_eligibility.md 7절
# 상태 라벨은 fallbackText에만 쓴다. 화면 문구는 React가 정한다.
POLICY_STATUS_LABELS = {
    "ELIGIBLE": "자격 충족 가능",
    "NEED_MORE_INFO": "추가 확인 필요",
    "INELIGIBLE": "자격 미충족",
    "NOT_SUPPORTED": "판정 미지원",
}

# 입력 카드·fallbackText에 쓰는 state 경로의 한국어 이름.
# TODO: M1 목업에 나오는 경로만 있다. 전체 목록은 용현 명세(4절 입력 표)와 맞춘다
FIELD_LABELS = {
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


def build_policy_card(result: dict[str, Any]) -> dict[str, Any]:
    """policy_judge_eligibility ToolResult로 PolicyResultCard를 만든다."""
    data = result["data"]
    missing_fields = result["missing_fields"]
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
