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
    make_general_input,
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


HISTORY = [
    {"role": "USER", "content": "통근은 20분이면 좋겠어", "components": []},
    {"role": "ASSISTANT", "content": "지역 3곳을 찾았어요.", "components": []},
]


def test_first_question_is_sent_alone() -> None:
    assert make_general_input("전입신고가 뭐야?", []) == "전입신고가 뭐야?"


@pytest.mark.anyio
async def test_recent_messages_are_sent_with_question() -> None:
    sent = []

    def reply(messages: list[tuple[str, str]]) -> GeneralAnswer:
        sent.append(messages[-1][1])
        return GeneralAnswer(kind=GeneralKind.UNCLEAR, answer="무엇을 찾아 드릴까요?")

    await make_general_llm(RunnableLambda(reply), 1.0)("그럼 월세는?", HISTORY)

    assert sent[0].startswith("[지난 대화]\n사용자: 통근은 20분이면 좋겠어\n집게: ")
    assert sent[0].endswith("[이번 말]\n그럼 월세는?")


@pytest.mark.anyio
async def test_only_numbers_said_by_user_can_be_repeated() -> None:
    """지난 답변의 수치는 다시 말하지 못한다. 근거 없이 결과를 옮기는 것을 막는다."""

    def llm(answer: str):
        result = GeneralAnswer(kind=GeneralKind.UNCLEAR, answer=answer)
        return make_general_llm(RunnableLambda(lambda _: result), 1.0)

    await llm("통근 20분으로 찾을까요?")("그걸로", HISTORY)
    with pytest.raises(ValueError, match="UNKNOWN_NUMBER"):
        await llm("지역 3곳이 있어요.")("그걸로", HISTORY)
