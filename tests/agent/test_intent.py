"""
의도 분류 테스트. LLM은 가짜 함수로 대신한다. Valkey·서버 없이 돈다.
실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_intent.py -v
"""

import pytest
from pydantic import ValidationError

from app.agent.intent import Intent, TaskName, classify_task, extract_intent


@pytest.mark.parametrize(
    "text, expected",
    [
        ("관악구 근처 살기 좋은 동네 추천해줘", TaskName.RECOMMEND_REGIONS),
        ("청년월세 지원 받을 수 있어?", TaskName.JUDGE_ELIGIBILITY),
        # 띄어쓰기가 달라도 같은 키워드로 본다
        ("월세 지원 받을 수 있어?", TaskName.JUDGE_ELIGIBILITY),
        # "월세"는 두 Task에 다 나온다. 정책 키워드가 없으면 지역추천
        ("월세 싼 동네 알려줘", TaskName.RECOMMEND_REGIONS),
        # "추천"은 지역 키워드지만, 정책 키워드를 먼저 검사한다
        ("청년 정책 추천해줘", TaskName.JUDGE_ELIGIBILITY),
        ("오늘 날씨 어때?", None),
    ],
)
def test_classify_task(text: str, expected: TaskName | None) -> None:
    assert classify_task(text) == expected


async def fake_llm(text: str) -> Intent:
    """성공하는 가짜 LLM. TEXT의 키워드 분류와 다른 답을 준다."""
    return Intent(task=TaskName.FIND_NOTICES)


async def broken_llm(text: str) -> Intent:
    """실패하는 가짜 LLM. 오류 메시지에 사용자 문장이 들어 있는 경우를 흉내 낸다."""
    raise RuntimeError(f"LLM 장애: {text}")


TEXT = "동네 추천해줘"  # 키워드로는 RECOMMEND_REGIONS


@pytest.mark.anyio
async def test_extract_intent_uses_llm_result() -> None:
    """LLM이 성공하면 키워드가 아니라 LLM 결과를 쓴다."""
    intent = await extract_intent(TEXT, fake_llm)
    assert intent.task == TaskName.FIND_NOTICES


@pytest.mark.anyio
async def test_extract_intent_keeps_llm_null() -> None:
    """LLM이 "해당 없음"으로 고르면 실패가 아니다. 키워드로 다시 분류하지 않는다."""

    async def null_llm(text: str) -> Intent:
        return Intent(task=None)

    intent = await extract_intent(TEXT, null_llm)
    assert intent.task is None


@pytest.mark.anyio
async def test_extract_intent_falls_back_to_keywords(caplog: pytest.LogCaptureFixture) -> None:
    """LLM이 실패하면 키워드로 분류한다. 로그에는 예외 종류만 남기고 사용자 문장은 남기지 않는다."""
    intent = await extract_intent(TEXT, broken_llm)
    assert intent.task == TaskName.RECOMMEND_REGIONS
    assert "RuntimeError" in caplog.text
    assert TEXT not in caplog.text


@pytest.mark.anyio
async def test_extract_intent_without_llm() -> None:
    """LLM이 없으면 키워드로 분류한다."""
    intent = await extract_intent(TEXT, None)
    assert intent.task == TaskName.RECOMMEND_REGIONS


@pytest.mark.parametrize(
    "answer",
    [
        {},  # 키를 빼먹음
        {"task": "BUY_HOUSE"},  # 없는 Task
        {"task": None, "reason": "모름"},  # 모르는 키
    ],
)
def test_intent_rejects_wrong_shape(answer: dict[str, str | None]) -> None:
    """형식이 틀린 LLM 답은 통과시키지 않는다. 그래야 폴백이 동작한다."""
    with pytest.raises(ValidationError):
        Intent.model_validate(answer)
