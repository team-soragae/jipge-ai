"""대화 조건 저장 테스트. LLM이 뽑은 결과를 직접 만들어 넣는다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_conditions.py -v
"""

from typing import Any

import pytest

from app.agent.conditions import choose_changes, merge_conditions, sounds_hypothetical
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit

JUDGE = TaskName.JUDGE_ELIGIBILITY
SIMULATE = TaskName.SIMULATE_ELIGIBILITY
INCOME = SlotPath.INCOME_HOUSEHOLDMONTHLYKRW


def income(value: str, scope: Scope) -> SlotItem:
    return SlotItem(scope=scope, path=INCOME, value=value, unit=Unit.MANWON, period=Period.MONTH)


REAL_300 = income("300", Scope.CONDITIONS)
IF_300 = income("300", Scope.WHAT_IF)


# 번호는 docs/agent/agent-eval-design.md 2절 "C3 테스트" 표와 같다
@pytest.mark.parametrize(
    "text, task, slots, expected",
    [
        ("월급이 300이 되면 지원돼?", SIMULATE, [IF_300], {}),
        ("월급이 300이 되면 지원돼?", SIMULATE, [REAL_300], {}),
        ("월급이 300이 되면 지원돼?", JUDGE, [IF_300], {}),
        ("만약 월급이 300이면 지원돼?", JUDGE, [REAL_300], {}),
        ("이직해서 이제 월급이 300이야. 지원돼?", JUDGE, [REAL_300], {INCOME: 3_000_000}),
        ("월급 300인데 청년월세 공고 찾아줘", TaskName.FIND_NOTICES, [REAL_300], {}),
        ("오늘 날씨 어때?", None, [], {}),
    ],
    ids=[
        "1-가정",
        "2-값을-잘못-뽑음",
        "3-의도를-잘못-뽑음",
        "4-둘-다-틀림",
        "6-실제",
        "저장-안-하는-Task",
        "조건-없음",
    ],
)
def test_choose_changes(
    text: str, task: TaskName | None, slots: list[SlotItem], expected: dict[SlotPath, Any]
) -> None:
    """가정은 LLM이 틀려도 저장하지 않고, 실제 조건은 저장한다."""
    assert choose_changes(text, Intent(task=task, slots=slots)) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("만약 월급이 300이면 지원돼?", True),
        ("보증금이 1500이라고 치면 결과가 달라져?", True),
        ("보증금 700에 월세 48이면 지원 대상인가?", False),  # 실제 조건
        ("성수역까지 40분 안 동네 추천해줘", False),
    ],
)
def test_sounds_hypothetical(text: str, expected: bool) -> None:
    assert sounds_hypothetical(text) == expected


def test_merge_conditions_changes_only_given_paths() -> None:
    """월세만 바꾸면 보증금과 지역은 그대로다. 받은 조건은 고치지 않는다."""
    saved = {
        "region": {"sigunguCodes": ["11680"]},
        "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 600_000},
        "work": None,
    }
    changes = {
        SlotPath.BUDGET_MONTHLYRENTMAXKRW: 500_000,
        SlotPath.WORK_ADDRESS: "성수역",
        SlotPath.PREFERENCES: ["SAFETY"],
    }
    assert merge_conditions(saved, changes) == {
        "region": {"sigunguCodes": ["11680"]},
        "budget": {"depositMaxKrw": 10_000_000, "monthlyRentMaxKrw": 500_000},
        "work": {"address": "성수역"},
        "preferences": ["SAFETY"],
    }
    assert saved["budget"]["monthlyRentMaxKrw"] == 600_000


def test_merge_conditions_starts_empty() -> None:
    assert merge_conditions({}, {INCOME: 3_000_000}) == {
        "income": {"householdMonthlyKrw": 3_000_000}
    }


@pytest.mark.parametrize(
    ("saved", "said", "expected"),
    [
        ({"birthYear": 1999}, {"person.birthDate": "1999-03-05"}, {"birthDate": "1999-03-05"}),
        ({"birthDate": "1999-03-05"}, {"person.birthYear": 1999}, {"birthDate": "1999-03-05"}),
        ({"birthDate": "1999-03-05"}, {"person.birthYear": 1998}, {"birthYear": 1998}),
    ],
    ids=["생일을-더-말함", "같은-연도", "연도를-고침"],
)
def test_keeps_one_birth_value(
    saved: dict[str, Any], said: dict[str, Any], expected: dict[str, Any]
) -> None:
    assert merge_conditions({"person": saved}, said) == {"person": expected}
