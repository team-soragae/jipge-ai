"""Card Adapter 테스트 (M1 목업 기준). Valkey·서버 없이 돈다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_cards.py -v
카드 수치는 원본 ToolResult와 같아야 한다(NFR-014). 레포 간 JSON은 camelCase다.
"""

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from app.agent.cards import (
    FIELD_LABELS,
    _krw_label,
    build_notice_card,
    build_policy_card,
    build_region_card,
)
from app.domains.policy.schemas import Notice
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

    assert card["fallbackText"] == (
        "추천 동네 3곳: 1. 동대문구 청량리동(예상 통근 31분, 강점 통근·비용, 월세 유리) / "
        "2. 동대문구 회기동(예상 통근 35분, 강점 비용·공원, 전월세 비슷) / "
        "3. 동대문구 이문동(예상 통근 38분, 강점 비용·공원, 월세만 예산 내)"
    )


def _no_result(relax: list[dict[str, Any]]) -> dict[str, Any]:
    """결과 없음 ToolResult. 목업에서 regions·relax_suggestions만 바꾼다."""
    result = load_mock_result("housing_recommend_regions")
    result["data"]["regions"] = []
    result["data"]["relax_suggestions"] = relax
    return result


def test_region_card_no_result_fallback_lists_every_suggestion() -> None:
    card = build_region_card(
        _no_result(
            [
                {"path": "conditions.commute.maxMinutes", "value": 50, "region_count": 3},
                {
                    "path": "conditions.housing.areaBands",
                    "value": ["UNDER_20", "A20_40", "A40_60"],
                    "region_count": 2,
                },
                {
                    "path": "conditions.housing.buildingTypes",
                    "value": ["APT", "ROW_HOUSE", "OFFICETEL", "DETACHED"],
                    "region_count": 4,
                },
            ]
        )
    )

    assert card["props"]["regions"] == []
    assert card["props"]["relaxSuggestions"][1] == {
        "path": "conditions.housing.areaBands",
        "value": ["UNDER_20", "A20_40", "A40_60"],
        "regionCount": 2,
    }
    assert card["fallbackText"] == (
        "조건에 맞는 동네가 없어요. 바꿔 볼 조건: 최대 통근 50분이면 3곳 / "
        "면적을 20㎡ 이하·20~40㎡·40~60㎡로 넓히면 2곳 / 주택 유형을 전체로 넓히면 4곳"
    )


def test_region_card_no_result_budget_amounts() -> None:
    card = build_region_card(
        _no_result(
            [
                {
                    "path": "conditions.budget.monthlyRentMaxKrw",
                    "value": 550_000,
                    "region_count": 1,
                },
                {
                    "path": "conditions.budget.depositMaxKrw",
                    "value": 110_000_000,
                    "region_count": 2,
                },
            ]
        )
    )

    assert card["fallbackText"] == (
        "조건에 맞는 동네가 없어요. 바꿔 볼 조건: 월세 상한 55만원이면 1곳 / "
        "보증금 상한 1억 1,000만원이면 2곳"
    )


def test_region_card_no_result_without_suggestions() -> None:
    card = build_region_card(_no_result([]))

    assert card["fallbackText"] == (
        "조건에 맞는 동네를 찾지 못했어요. 예산이나 통근 조건을 바꿔 다시 찾아 주세요."
    )


@pytest.mark.parametrize(
    "won, label",
    [
        (550_000, "55만원"),
        (100_000_000, "1억원"),
        (110_000_000, "1억 1,000만원"),
        (12_345_000_000, "123억 4,500만원"),
        (333_333, "333,333원"),  # 만원 단위가 아니면 원 그대로
    ],
)
def test_krw_label(won: int, label: str) -> None:
    assert _krw_label(won) == label


def test_unknown_relax_path_is_left_out_of_fallback() -> None:
    card = build_region_card(
        _no_result(
            [
                {"path": "conditions.unknown", "value": 1, "region_count": 1},
                {"path": "conditions.commute.maxMinutes", "value": 50, "region_count": 3},
            ]
        )
    )

    assert card["fallbackText"] == "조건에 맞는 동네가 없어요. 바꿔 볼 조건: 최대 통근 50분이면 3곳"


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


@pytest.mark.parametrize("reason_code", [None, "NOT_COMPARABLE"])
def test_region_fallback_leaves_out_type_label_when_not_compared(reason_code: str | None) -> None:
    # 거래 유형을 하나만 골랐거나(None) 비교할 수 없으면 전월세 라벨을 뺀다
    result = load_mock_result("housing_recommend_regions")
    region = result["data"]["regions"][0]
    result["data"]["regions"] = [region]
    region["type_advice"] = {"recommended_type": None, "reason_code": reason_code}

    card = build_region_card(result)

    assert (
        card["fallbackText"]
        == "추천 동네 1곳: 1. 동대문구 청량리동(예상 통근 31분, 강점 통근·비용)"
    )


def test_relax_fallback_lists_building_types_when_not_all() -> None:
    card = build_region_card(
        _no_result(
            [
                {
                    "path": "conditions.housing.buildingTypes",
                    "value": ["APT", "OFFICETEL"],
                    "region_count": 2,
                }
            ]
        )
    )

    assert card["fallbackText"] == (
        "조건에 맞는 동네가 없어요. 바꿔 볼 조건: 주택 유형을 아파트·오피스텔로 넓히면 2곳"
    )


def test_policy_card_asks_same_condition_once() -> None:
    """정책마다 이유가 달라 같은 경로가 두 번 와도 카드에는 한 번만 나온다."""
    result = load_mock_result("policy_judge_eligibility")
    path = "conditions.person.birthDate"
    result["missing_fields"] = [
        {"path": path, "reason_code": "A", "required_by": ["MOLIT_YOUTH_MONTHLY_RENT"]},
        {"path": path, "reason_code": "B", "required_by": ["SEOUL_YOUTH_MONTHLY_RENT"]},
    ]
    assert build_policy_card(result)["props"]["missingFields"] == [
        {
            "path": path,
            "label": "생년월일",
            "requiredBy": ["MOLIT_YOUTH_MONTHLY_RENT", "SEOUL_YOUTH_MONTHLY_RENT"],
        }
    ]


def test_every_policy_condition_has_korean_label() -> None:
    """명세 4절에 경로가 늘면 실패한다. 이름이 없으면 카드에 영어 경로가 나온다."""
    spec = Path(__file__).parents[2] / "docs/tools/policy_judge_eligibility.md"
    paths = set(re.findall(r"\| `(conditions\.\w+\.\w+)` \|", spec.read_text("utf-8")))
    assert paths == set(FIELD_LABELS)


def notice_result(*changes: dict[str, Any]) -> dict[str, Any]:
    """공고 목록 결과. 실제 Tool의 Notice 모델로 만들어 필드 이름이 바뀌면 테스트가 깨진다."""
    base = {
        "notice_id": "notice_1",
        "policy_id": None,
        "provider": "SH",
        "title": "행복주택 모집공고",
        "district": "강서구",
        "sigungu_code": "11500",
        "notice_date": "2026-12-23",
        "apply_start": "2027-01-11",
        "apply_end": "2027-01-13",
        "apply_status": "UPCOMING",
        "is_previous": False,
        "expected_next_month": None,
        "url": "https://example.com/notice/1",
    }
    notices = [Notice(**(base | change)).model_dump(mode="json") for change in changes]
    return {
        "data": {"notices": notices, "passages": []},
        "basis": {"evaluation_date": "2027-01-01"},
    }


def test_notice_card_keeps_tool_values() -> None:
    card = build_notice_card(notice_result({}))

    assert (card["type"], card["schemaVersion"]) == ("NoticeListCard", 1)
    assert card["props"] == {
        "notices": [
            {
                "noticeId": "notice_1",
                "policyId": None,
                "title": "행복주택 모집공고",
                "sigunguCode": "11500",
                "applyStartDate": "2027-01-11",
                "applyEndDate": "2027-01-13",
                "status": "UPCOMING",
                "isPrevious": False,
                "nextExpectedText": None,
                "url": "https://example.com/notice/1",
            }
        ],
        "evaluationDate": "2027-01-01",
    }
    assert card["fallbackText"] == (
        "공고 1건: 행복주택 모집공고(강서구, 접수 예정, 2027-01-11~2027-01-13)"
    )


def test_notice_card_marks_previous_notice() -> None:
    """이전 공고를 지금 모집 중인 것처럼 보여 주지 않는다(D-31)."""
    previous = {"apply_status": "CLOSED", "is_previous": True, "expected_next_month": "2027-05"}
    seoul = {"district": None, "sigungu_code": None, "apply_start": None, "apply_end": None}
    card = build_notice_card(notice_result(previous | seoul))

    notice = card["props"]["notices"][0]
    assert (notice["isPrevious"], notice["nextExpectedText"]) == (True, "2027년 5월")
    assert card["fallbackText"] == ("공고 1건: 행복주택 모집공고(서울 전체, 접수 마감, 이전 공고)")


def test_notice_card_without_notices() -> None:
    card = build_notice_card(notice_result())

    assert card["props"]["notices"] == []
    assert card["fallbackText"] == "조건에 맞는 공고를 찾지 못했어요."


def test_notice_fallback_stays_within_limit() -> None:
    """공고명이 길고 많아도 500자를 넘지 않는다. 카드에는 모두 넣는다."""
    card = build_notice_card(notice_result(*[{"title": "가" * 200}] * 10))

    assert len(card["props"]["notices"]) == 10
    assert len(card["fallbackText"]) <= 500
