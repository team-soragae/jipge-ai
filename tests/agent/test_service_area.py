"""서울 밖 지역의 공고를 물었는지 보는 규칙 테스트 (D-10)."""

import pytest

from app.agent.intent import Intent, Period, Scope, SlotItem, SlotPath, TaskName, Unit
from app.agent.service_area import asks_outside_seoul


def district(value: str) -> SlotItem:
    return SlotItem(
        scope=Scope.CONDITIONS,
        path=SlotPath.REGION_SIGUNGUCODES,
        value=value,
        unit=Unit.NONE,
        period=Period.NONE,
    )


@pytest.mark.parametrize(
    ("text", "districts", "expected"),
    [
        ("부산 공고 찾아줘", [], (True, False)),
        ("경기도 지원정책 알려줘", [], (True, False)),
        ("수원시 공고 찾아줘", ["수원시"], (True, False)),
        ("수원 공고 찾아줘", ["수원"], (True, False)),
        ("성남시 분당구 공고", ["성남시 분당구"], (True, False)),
        ("부산 강서구 공고", ["부산 강서구"], (True, False)),
        # LLM이 구 이름만 뽑아도 서울 강서구로 보지 않는다
        ("부산 강서구 공고", ["강서구"], (True, False)),
        # 서울도 함께 물었다
        ("수원시랑 강서구 공고", ["수원시", "강서구"], (True, True)),
        ("서울이랑 부산 공고", [], (True, True)),
        # 서울이다
        ("강서구 공고 찾아줘", ["강서구"], (False, True)),
        ("서울시 공고 찾아줘", ["서울시"], (False, True)),
        ("공고 찾아줘", [], (False, False)),
        ("신림동 공고 찾아줘", ["신림동"], (False, False)),
        ("동대구가 아니라 동대문구 공고", ["동대문구"], (False, True)),
        ("세종대 근처 공고", [], (False, False)),
    ],
)
def test_asks_outside_seoul(text: str, districts: list[str], expected: tuple[bool, bool]) -> None:
    intent = Intent(task=TaskName.FIND_NOTICES, slots=[district(name) for name in districts])
    assert asks_outside_seoul(text, intent) == expected
