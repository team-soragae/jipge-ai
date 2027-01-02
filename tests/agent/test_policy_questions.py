"""지원정책 판정 뒤 다음에 물을 조건을 고르는 규칙 테스트.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_policy_questions.py -v
"""

from typing import Any

import pytest

from app.agent.cards import FIELD_LABELS
from app.agent.intent import SlotPath
from app.agent.policy_questions import (
    CONDITION_NAMES,
    MAX_QUESTIONS,
    QUESTIONS,
    choose_questions,
    describe_undecided,
)
from app.domains.policy.schemas import ConditionId

HOME, BIRTH = "conditions.asset.ownsHome", "conditions.person.birthDate"
RELATION = "conditions.lease.landlordRelation"  # 채팅이 아직 못 받는 조건


def judged(
    missing: dict[str, list[str]],
    *,
    a: str = "NEED_MORE_INFO",
    b: str = "NEED_MORE_INFO",
    conditions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """정책 A·B의 판정 결과. missing은 {조건 경로: 그 조건이 필요한 정책}이다.

    conditions는 두 정책에 똑같이 넣는 {조건 ID: 결과}다.
    """
    return {
        "status": "NEED_MORE_INFO",
        "data": {
            "policies": [
                {
                    "policy_id": i,
                    "policy_name": f"정책{i}",
                    "eligibility_status": s,
                    "conditions": [
                        {"condition_id": c, "result": value, "criterion_text": c}
                        for c, value in (conditions or {}).items()
                    ],
                }
                for i, s in (("A", a), ("B", b))
            ]
        },
        "missing_fields": [{"path": p, "required_by": ids} for p, ids in missing.items()],
    }


def test_questions_are_understood_and_named() -> None:
    """채팅이 못 알아듣는 조건을 묻지 않는다."""
    assert set(QUESTIONS) <= {f"conditions.{path}" for path in SlotPath}
    assert set(QUESTIONS) <= set(FIELD_LABELS)


def test_asks_few_in_order() -> None:
    result = judged({path: ["A"] for path in reversed(QUESTIONS)})
    assert choose_questions(result) == list(QUESTIONS)[:MAX_QUESTIONS]


def test_does_not_ask_tenure_with_rent() -> None:
    """월세 금액을 물을 때는 전세인지 월세인지 함께 묻지 않는다."""
    rent, tenure = "conditions.lease.monthlyRentKrw", "conditions.lease.tenureType"
    assert choose_questions(judged({rent: ["A"], tenure: ["A"]})) == [rent]
    assert choose_questions(judged({tenure: ["A"]})) == [tenure]


def test_does_not_ask_for_ineligible_policy() -> None:
    assert choose_questions(judged({HOME: ["A"]}, a="INELIGIBLE")) == []
    assert choose_questions(judged({HOME: ["A", "B"]}, a="INELIGIBLE")) == [HOME]


def test_says_check_yourself_when_nothing_to_ask() -> None:
    text = describe_undecided(judged({RELATION: ["A"]}))
    assert "직접 확인해 주세요" in text and "알려 주세요" not in text


def test_asks_birthday_only_when_year_is_known() -> None:
    """연도를 알아도 생년월일이 부족하면 생일을 묻는다. 모르면 연도만 묻는다."""
    result = judged({BIRTH: ["A"]})
    assert "생년월일" not in describe_undecided(result)
    text = describe_undecided(result, 1997)
    assert "생년월일" in text and "1997년 3월 5일생" in text


def test_every_condition_has_name() -> None:
    assert set(CONDITION_NAMES) == set(ConditionId)


def test_says_what_is_confirmed_and_what_is_left() -> None:
    """무엇이 기준에 맞고 무엇이 남았는지 정책별로 이름을 말한다."""
    result = judged({RELATION: ["A"]}, conditions={"AGE": "PASS", "ASSET": "UNKNOWN"})
    text = describe_undecided(result)
    assert "정책A: 조건 2개 중 1개가 기준에 맞아요(나이)." in text
    assert "- 정책A: 재산\n- 정책B: 재산\n" in text


def test_says_which_condition_failed() -> None:
    result = judged({HOME: ["B"]}, a="INELIGIBLE", conditions={"AGE": "PASS", "INCOME": "FAIL"})
    assert "정책A: 기준에 맞지 않는 조건이 있어요(소득)." in describe_undecided(result)


def test_says_nothing_is_judged_once() -> None:
    text = describe_undecided(judged({HOME: ["A"]}, conditions={"AGE": "UNKNOWN"}))
    assert "아직 판정할 수 있는 조건이 없어요" in text and "정책A" not in text


@pytest.mark.parametrize("found", ["PASS", "FAIL", "UNKNOWN"])
def test_never_promises_benefit(found: str) -> None:
    text = describe_undecided(judged({HOME: ["B"]}, conditions={"AGE": found, "ASSET": "UNKNOWN"}))
    assert "받을 수 있" not in text and "가능성" not in text
