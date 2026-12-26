"""Card Adapter 테스트 (M1 목업 기준). Valkey·서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_cards.py -v
카드 수치는 원본 ToolResult와 같아야 한다(NFR-014). 레포 간 JSON은 camelCase다.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from app.agent.cards import build_policy_card, build_region_card
from app.tools.mock_results import load_mock_result


def _all_keys(value: Any) -> Iterator[str]:
    """dict·list 안쪽까지 내려가며 모든 키를 꺼낸다."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _all_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _all_keys(child)


@pytest.mark.parametrize(
    "tool_name, build_card",
    [
        ("housing_recommend_regions", build_region_card),
        ("policy_judge_eligibility", build_policy_card),
    ],
)
def test_card_keys_are_camel_case(
    tool_name: str, build_card: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    card = build_card(load_mock_result(tool_name))

    assert [key for key in _all_keys(card) if "_" in key] == []


def test_region_card_keeps_tool_values() -> None:
    result = load_mock_result("housing_recommend_regions")
    card = build_region_card(result)
    source = result["data"]["regions"]
    regions = card["props"]["regions"]

    assert card["type"] == "RegionRecommendationCard"
    assert card["schemaVersion"] == 1
    assert len(regions) == len(source)
    assert regions[0]["commuteMinutes"] == source[0]["commute_minutes"]
    assert (
        regions[0]["marketPrices"][0]["depositKrw"] == source[0]["market_prices"][0]["deposit_krw"]
    )
    assert card["props"]["evaluationDate"] == result["basis"]["evaluation_date"]


def test_region_card_estimate_range() -> None:
    card = build_region_card(load_mock_result("housing_recommend_regions"))
    regions = card["props"]["regions"]

    # 동 시세면 추정 범위가 없다
    assert regions[0]["marketPrices"][0]["estimateRange"] is None
    # 구 추정이면 25~75 백분위 범위를 넣는다 (회기동 전세)
    assert regions[1]["marketPrices"][0]["estimateRange"]["depositP25Krw"] == 130000000


def test_region_card_fallback_text() -> None:
    card = build_region_card(load_mock_result("housing_recommend_regions"))

    assert card["fallbackText"] == "추천 지역 3곳: 1위 동대문구 청량리동(통근 31분)"


def test_policy_card_keeps_tool_values() -> None:
    result = load_mock_result("policy_judge_eligibility")
    card = build_policy_card(result)
    molit, seoul = card["props"]["policies"]

    assert card["type"] == "PolicyResultCard"
    assert card["schemaVersion"] == 1
    assert molit["status"] == "NEED_MORE_INFO"
    assert molit["benefit"] is None
    assert molit["costComparison"] is None
    assert seoul["status"] == "ELIGIBLE"
    assert seoul["benefit"]["monthlyAmountKrw"] == 200000
    assert seoul["costComparison"] == {
        "beforeMonthlyKrw": 570000,
        "afterMonthlyKrw": 370000,
        "monthlySupportKrw": 200000,
    }
    assert len(card["props"]["missingFields"]) == len(result["missing_fields"])
    assert card["props"]["ruleVersion"] == result["rule_version"]


def test_policy_card_hides_internal_fields() -> None:
    card = build_policy_card(load_mock_result("policy_judge_eligibility"))
    keys = set(_all_keys(card))

    # 명세 7절 "제외": required_paths, 규칙 버전 외 내부 정보
    assert "requiredPaths" not in keys
    assert "whatIfChanges" not in keys


def test_policy_card_fallback_text_matches_spec() -> None:
    card = build_policy_card(load_mock_result("policy_judge_eligibility"))

    # docs/tools/policy_judge_eligibility.md 12절 "같은 결과의 Card DTO"와 같은 문장
    assert card["fallbackText"] == (
        "국토부 청년월세 지원: 추가 확인 필요(추가 정보: 부모 포함 가구원 수, "
        "부모 포함 가구 월소득, 부모 포함 가구 재산) / "
        "서울시 청년월세 지원: 자격 충족 가능(월 최대 200,000원)"
    )
