"""바뀐 조건 문구 테스트.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_condition_text.py -v
"""

from typing import Any

import pytest

from app.agent.condition_text import add_condition_text, describe_condition
from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit

ANSWER = "카드를 확인해 보세요."


def rent(value: str, scope: Scope = Scope.CONDITIONS) -> SlotItem:
    return SlotItem(
        scope=scope,
        path=SlotPath.BUDGET_MONTHLYRENTMAXKRW,
        value=value,
        unit=Unit.MANWON,
        period=Period.NONE,
    )


EXAMPLES: dict[SlotPath, tuple[Any, str]] = {
    SlotPath.WORK_ADDRESS: ("성수역", "직장 성수역"),
    SlotPath.COMMUTE_MAXMINUTES: (40, "통근 40분 이내"),
    SlotPath.BUDGET_DEPOSITMAXKRW: (120_000_000, "보증금 1억 2,000만 원 이하"),
    SlotPath.BUDGET_MONTHLYRENTMAXKRW: (555_000, "월세 55만 5,000원 이하"),
    SlotPath.HOUSING_RENTTYPES: (["JEONSE", "MONTHLY"], "거래 유형 전세·월세"),
    SlotPath.PREFERENCES: (["SAFETY", "PARK"], "선호 조건 안전·공원"),
    SlotPath.REGION_SIGUNGUCODES: (["11680", "11710"], "희망 지역 강남구·송파구"),
    SlotPath.LEASE_SIGUNGUCODE: ("11620", "지금 사는 곳 관악구"),
    SlotPath.LEASE_DEPOSITKRW: (0, "지금 집 보증금 0원"),
    SlotPath.LEASE_MONTHLYRENTKRW: (480_000, "지금 집 월세 48만 원"),
    SlotPath.LEASE_TENURETYPE: ("MONTHLY_RENT", "지금 집 월세"),
    SlotPath.PERSON_BIRTHYEAR: (1999, "1999년생"),
    SlotPath.PERSON_LIVESWITHPARENTS: (False, "부모님과 따로 거주"),
    SlotPath.HOUSEHOLD_SIZE: (1, "가구원 1명"),
    SlotPath.PERSON_BIRTHDATE: ("1999-03-05", "생년월일"),  # 날짜는 적지 않는다
    # 소득·자산은 값을 적지 않는다
    SlotPath.INCOME_HOUSEHOLDMONTHLYKRW: (3_000_000, "월 소득"),
    SlotPath.ASSET_OWNSHOME: (True, "주택 보유 여부"),
}


@pytest.mark.parametrize("path", list(SlotPath))
def test_describe_condition(path: SlotPath) -> None:
    """모든 조건에 문구가 있다. 새 경로를 더하면 여기서 실패한다."""
    value, expected = EXAMPLES[path]
    assert describe_condition(path, value) == expected


@pytest.mark.parametrize(
    "text, task, slots, expected",
    [
        (
            "월세 50까지로 다시 추천해줘",
            TaskName.RECOMMEND_REGIONS,
            [rent("50")],
            f"조건을 반영했어요: 월세 50만 원 이하\n\n{ANSWER}",
        ),
        (
            "만약 월세가 50까지면 어디가 좋아?",
            TaskName.RECOMMEND_REGIONS,
            [rent("50")],
            f"{ANSWER}\n\n가정으로 보고 저장하지 않은 조건이 있어요: 월세 50만 원 이하\n"
            "지금 실제 조건인가요? 맞으면 '만약' 같은 말을 빼고 다시 질문해 주세요.",
        ),
        # LLM도 가정으로 뽑았으면 묻지 않는다
        (
            "만약 월세가 50까지면 어디가 좋아?",
            TaskName.RECOMMEND_REGIONS,
            [rent("50", Scope.WHAT_IF)],
            ANSWER,
        ),
        # 이미 저장된 값과 같으면 바뀐 것이 아니다
        ("월세 60까지로 추천해줘", TaskName.RECOMMEND_REGIONS, [rent("60")], ANSWER),
        # 조건을 저장하지 않는 Task
        ("월세 50 공고 찾아줘", TaskName.FIND_NOTICES, [rent("50")], ANSWER),
        ("동네 추천해줘", TaskName.RECOMMEND_REGIONS, [], ANSWER),
    ],
    ids=["저장함", "실제인지-물음", "가정", "같은-값", "저장-안-하는-Task", "조건-없음"],
)
def test_add_condition_text(
    text: str, task: TaskName, slots: list[SlotItem], expected: str
) -> None:
    state = {"conditions": {"budget": {"monthlyRentMaxKrw": 600_000}}}
    assert add_condition_text(ANSWER, state, text, Intent(task=task, slots=slots)) == expected
