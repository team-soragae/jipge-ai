"""일반 답변 LLM과 답변 검사 테스트. 모델은 가짜다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_general_llm.py -v
"""

import pytest
from langchain_core.runnables import RunnableLambda

from app.agent.general_llm import (
    GENERAL_NOTICE,
    LEGAL_TEXT,
    TERM_TEXT,
    GeneralAnswer,
    GeneralKind,
    check_general,
    compose_general,
    make_general_llm,
)


def test_kind_is_chosen_before_answer_is_written() -> None:
    assert list(GeneralAnswer.model_json_schema()["properties"]) == ["kind", "answer"]


@pytest.mark.parametrize(
    ("kind", "answer", "reason"),
    [
        (GeneralKind.OUT_OF_SCOPE, " ", "EMPTY"),
        (GeneralKind.HOUSING_GENERAL, "전세가 더 안전해요.", "BANNED_EXPRESSION"),
        (GeneralKind.HOUSING_GENERAL, "계약해도 괜찮아요.", "BANNED_EXPRESSION"),
        (GeneralKind.HOUSING_GENERAL, "14일 안에 신고해요.", "UNKNOWN_NUMBER"),
        (GeneralKind.HOUSING_GENERAL, "제3조에 있어요.", "UNKNOWN_NUMBER"),
        (GeneralKind.LIVING_ISSUE, "집주인에게 연락해 보세요.", "NO_PLANNED_NOTICE"),
    ],
)
def test_bad_answer_is_rejected(kind: GeneralKind, answer: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        check_general(GeneralAnswer(kind=kind, answer=answer), "전입신고가 뭐야?")


def test_number_in_question_can_be_repeated() -> None:
    result = GeneralAnswer(kind=GeneralKind.UNCLEAR, answer="통근 20분으로 동네를 찾아 드릴까요?")
    check_general(result, "통근은 20분!")


@pytest.mark.parametrize("answer", ["정부24에서 신고해요.", "1인 가구도 찾을 수 있어요."])
def test_number_in_name_is_allowed(answer: str) -> None:
    check_general(
        GeneralAnswer(kind=GeneralKind.HOUSING_GENERAL, answer=answer), "전입신고가 뭐야?"
    )


@pytest.mark.parametrize("answer", ["", "집주인은 보증금을 5%까지 올릴 수 있어요."])
@pytest.mark.parametrize(
    ("kind", "expected"),
    [(GeneralKind.LEGAL_JUDGMENT, LEGAL_TEXT), (GeneralKind.UNKNOWN_LEGAL_TERM, TERM_TEXT)],
)
def test_fixed_kind_never_shows_llm_answer(kind: GeneralKind, expected: str, answer: str) -> None:
    result = GeneralAnswer(kind=kind, answer=answer)
    check_general(result, "임차권등기명령이 뭐야?")
    assert compose_general(result) == expected


@pytest.mark.parametrize("kind", list(GeneralKind))
def test_only_general_explanation_gets_notice(kind: GeneralKind) -> None:
    answer = compose_general(GeneralAnswer(kind=kind, answer="답이에요."))
    assert (GENERAL_NOTICE in answer) == (kind == GeneralKind.HOUSING_GENERAL)


@pytest.mark.anyio
async def test_rejected_answer_is_not_returned() -> None:
    bad = GeneralAnswer(kind=GeneralKind.HOUSING_GENERAL, answer="보증금의 5%예요.")
    llm = make_general_llm(RunnableLambda(lambda _: bad), 1.0)
    with pytest.raises(ValueError, match="UNKNOWN_NUMBER"):
        await llm("중개 수수료가 얼마야?")
