"""공고를 찾을 때 LLM이 빠뜨린 구를 문장에서 채우는 규칙 테스트 (Refs #30)."""

import pytest

from app.agent.intent import (
    SEOUL_SIGUNGU_CODES,
    Intent,
    Period,
    Scope,
    SlotItem,
    SlotPath,
    TaskName,
    Unit,
)
from app.agent.spoken_district import fill_notice_districts, find_spoken_districts


def place(value: str, path: SlotPath = SlotPath.REGION_SIGUNGUCODES) -> SlotItem:
    return SlotItem(
        scope=Scope.CONDITIONS, path=path, value=value, unit=Unit.NONE, period=Period.NONE
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("동대문구 지원정책 알려줘", ["동대문구"]),
        ("동대문구지원정책알려줘", ["동대문구"]),
        ("서울 강서구 공고", ["강서구"]),
        ("서울시강서구 공고", ["강서구"]),
        ("강서구에서 신청할 수 있는 공고", ["강서구"]),
        ("강서구에 살고 싶은데 공고 있어?", ["강서구"]),
        ("강서구랑 관악구 공고 찾아줘", ["강서구", "관악구"]),
        ("강서구 공고 찾아줘, 강서구만", ["강서구"]),
        # 빼 달라는 구
        ("강서구 말고 다른 구 공고", []),
        ("강서구가 아니라 관악구 공고", ["관악구"]),
        ("강서구랑 관악구 빼고 공고 찾아줘", []),
        ("송파구 공고 찾아줘. 강서구는 제외하고", ["송파구"]),
        # 지금 살거나 다니는 곳
        ("관악구에 사는데 공고 찾아줘", []),
        ("지금 관악구에서 살고 있어. 강서구 공고 찾아줘", ["강서구"]),
        ("관악구 거주 중인데 공고 있어?", []),
        ("직장이 강남구인데 공고 찾아줘", []),
        # 구 이름이 아닌 말
        ("강서구청 공고", []),
        ("중구난방인 공고 정리해줘", []),
        ("서울 공고 찾아줘", []),
        ("다른 구 공고도 찾아 줘", []),
        ("신림동 공고 찾아줘", []),
    ],
)
def test_find_spoken_districts(text: str, expected: list[str]) -> None:
    assert find_spoken_districts(text) == expected


@pytest.mark.parametrize("name", SEOUL_SIGUNGU_CODES)
def test_every_seoul_district_is_found(name: str) -> None:
    """ "동대문구"와 "서대문구"처럼 비슷한 이름도 서로 섞이지 않는다."""
    assert find_spoken_districts(f"{name} 지원정책 알려줘") == [name]


def test_fills_district_dropped_by_llm() -> None:
    intent = Intent(task=TaskName.FIND_NOTICES, slots=[])
    filled = fill_notice_districts("동대문구 지원정책 알려줘", intent)
    assert filled.slots == [place("동대문구")]
    assert intent.slots == []  # 실행 기록에 남길 LLM의 원래 결과는 그대로다


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        # LLM이 지역을 뽑았으면 그 결과를 따른다
        (
            "강서구랑 관악구 공고",
            Intent(task=TaskName.FIND_NOTICES, slots=[place("관악구")]),
        ),
        (
            "관악구인데 공고 있어?",
            Intent(task=TaskName.FIND_NOTICES, slots=[place("관악구", SlotPath.LEASE_SIGUNGUCODE)]),
        ),
        # 서울이 아닌 강서구다
        ("부산 강서구 공고 찾아줘", Intent(task=TaskName.FIND_NOTICES, slots=[])),
        # 공고 찾기가 아니면 건드리지 않는다
        ("관악구 동네 추천해줘", Intent(task=TaskName.RECOMMEND_REGIONS, slots=[])),
        ("관악구 얘기야", Intent(task=None, slots=[])),
    ],
)
def test_keeps_intent(text: str, intent: Intent) -> None:
    assert fill_notice_districts(text, intent) is intent
