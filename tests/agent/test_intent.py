"""
키워드 의도 분류 테스트 (M1 임시). Valkey·서버 없이 돈다.
실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_intent.py -v
"""

import pytest

from app.agent.intent import TaskName, classify_task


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
