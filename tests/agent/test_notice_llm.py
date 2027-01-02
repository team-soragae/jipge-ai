"""공고 답변 LLM과 숫자 검사 테스트. 모델은 가짜이고 공고 문단은 모두 합성이다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_notice_llm.py -v
"""

from typing import Any

import pytest
from langchain_core.runnables import RunnableLambda

from app.agent.notice_llm import (
    NoticeAnswer,
    add_rank,
    check_answer,
    make_material,
    make_notice_llm,
)
from app.agent.prompts import NOTICE_PROMPT
from app.core.llm_log import start_llm_log


def passage(content: str) -> dict[str, Any]:
    return {
        "chunk_id": "chunk_SECRET",
        "notice_id": "n_SECRET",
        "notice_title": "가상주택 2026년 1차 공고",
        "source_title": "가상주택 2026년 1차 공고문",
        "page": 3,
        "clause": "2. 신청 자격",
        "content": content,
        "url": "https://example.com/1",
        "score": 0.98765,
    }


PASSAGES = [
    passage(
        "1 만 19세 이상 39세 이하\n총자산 34,500만원 이하, 자동차 4,542만원 이하\n"
        "월평균소득 100 % 이하(1인 가구 +20%p)\n보증금 2억 5천만 원, 계약금 1,200,000원\n"
        "접수 2026.12.01. ~ 12.05."
    ),
    passage("2순위는 월평균소득 120% 이하, 지원금 월 20만원, 자산 (24,500)만원 이하"),
]


def answer(text: str, *numbers: int, ranks: tuple[int, ...] = ()) -> NoticeAnswer:
    return NoticeAnswer(passages=list(numbers) or [1], ranks=list(ranks), answer=text)


def test_material_leaves_out_internal_values() -> None:
    material = make_material(PASSAGES)
    assert "34,500만원" in material
    for hidden in ("SECRET", "0.98765", "https://"):
        assert hidden not in material


def test_passages_are_chosen_before_answer_is_written() -> None:
    assert list(NoticeAnswer.model_json_schema()["properties"]) == ["passages", "ranks", "answer"]


@pytest.mark.parametrize(
    "text",
    [
        "총자산 34,500만원 이하예요.",
        "총자산 34500만 원 이하예요.",  # 쉼표와 공백은 달라도 된다
        "보증금은 2억 5천만원, 계약금은 1,200,000원이에요.",
        "소득은 100% 이하이고 1인 가구는 20%p를 더해요.",
        "만 19세부터 39세까지예요.",  # 앞의 "1 만"을 금액으로 읽지 않는다
        "접수는 2026년 12월 1일부터 5일까지예요.",  # 날짜 모양은 달라도 된다
        "가상주택 2026년 1차 공고 내용이에요.",
    ],
)
def test_numbers_in_passage_pass(text: str) -> None:
    check_answer(answer(text), PASSAGES)


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (answer(" "), "EMPTY"),
        (answer("자격이 있어요.", 3), "UNKNOWN_PASSAGE"),
        (answer("자격이 있어요.", 0), "UNKNOWN_PASSAGE"),
        (answer("https://example.com 을 보세요."), "LINK"),
        (answer("총자산 35,000만원 이하예요."), "UNKNOWN_MONEY"),
        (answer("총자산 3억 4,500만원 이하예요."), "UNKNOWN_MONEY"),  # 바꿔 쓴 금액
        (answer("총자산 34,500원 이하예요."), "UNKNOWN_MONEY"),  # 단위가 빠졌다
        (answer("보증금은 2억이에요."), "UNKNOWN_MONEY"),  # 뒤가 잘렸다
        (answer("소득 39% 이하예요."), "UNKNOWN_PERCENT"),  # 39는 나이다
        (answer("소득 120% 이하예요."), "UNKNOWN_PERCENT"),  # 고르지 않은 문단의 값
        (answer("45세까지예요."), "UNKNOWN_NUMBER"),
        (answer("20만원이에요.", 2, ranks=(3,)), "UNKNOWN_RANK"),
    ],
)
def test_bad_answer_is_rejected(result: NoticeAnswer, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        check_answer(result, PASSAGES)


def test_number_from_second_chosen_passage_passes() -> None:
    check_answer(answer("2순위는 120% 이하이고 월 20만원이에요.", 1, 2), PASSAGES)


def test_bracketed_money_in_notice_passes() -> None:
    check_answer(answer("자산은 24,500만원 이하예요.", 2), PASSAGES)


INCOME_TABLE = "가구당 월평균소득의 100퍼센트\n1인 가구 4,576,036 6,452,897"
ASSET_TABLE = "총자산가액(만원) | 자동차가액(만원)\n25,100 | 4,542"
RENT_TABLE = "임대보증금(천원) 월임대료(원)\n36,750 162,000"  # 단위가 섞여 있다


@pytest.mark.parametrize(
    ("text", "table"),
    [
        ("1인 가구는 4,576,036원 이하예요.", INCOME_TABLE),
        ("총자산 25,100만원, 자동차 4,542만 원 이하예요.", ASSET_TABLE),
    ],
)
def test_table_money_with_clear_unit_passes(text: str, table: str) -> None:
    check_answer(answer(text), [passage(table)])


@pytest.mark.parametrize(
    ("text", "table"),
    [
        ("1인 가구는 4,576,036만원 이하예요.", INCOME_TABLE),
        ("1인 가구는 4,576,037원 이하예요.", INCOME_TABLE),
        ("총자산 25,100원 이하예요.", ASSET_TABLE),
        ("총자산 25,100원 이하예요.", "총자산가액 25,100"),  # 단위를 알 수 없다
        ("월세는 162,000천원이에요.", RENT_TABLE),
    ],
)
def test_table_money_with_wrong_or_unclear_unit_is_rejected(text: str, table: str) -> None:
    with pytest.raises(ValueError, match="UNKNOWN_MONEY"):
        check_answer(answer(text), [passage(table)])


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (answer("20만원이에요.", ranks=(2,)), "20만원이에요.\n이 기준은 2순위에 적용돼요."),
        # 순위가 여럿이면 어느 순위의 기준인지 몰라 붙이지 않는다
        (answer("100% 이하예요.", ranks=(3, 2)), "100% 이하예요."),
        (answer("2순위는 20만원이에요.", ranks=(2,)), "2순위는 20만원이에요."),
        (answer("서류는 신분증이에요.", ranks=(2,)), "서류는 신분증이에요."),
        (answer("20만원이에요."), "20만원이에요."),
    ],
)
def test_missing_rank_is_added(result: NoticeAnswer, expected: str) -> None:
    assert add_rank(result) == expected


def test_ranks_written_together_are_read() -> None:
    passages = [passage("1·2순위 20만원, 3, 4순위 30만원")]
    check_answer(answer("20만원이에요.", ranks=(1, 2, 3, 4)), passages)


def test_no_passage_means_no_answer() -> None:
    check_answer(NoticeAnswer(passages=[], ranks=[], answer=""), PASSAGES)


@pytest.mark.anyio
async def test_llm_sends_passages_and_records_call() -> None:
    sent: list[Any] = []

    async def model(messages: Any) -> NoticeAnswer:
        sent.extend(messages)
        return answer("39세까지예요.")

    log = start_llm_log()
    result = await make_notice_llm(RunnableLambda(model), 1)("나이 기준은?", PASSAGES)
    assert result.answer == "39세까지예요."
    assert sent[0] == ("system", NOTICE_PROMPT)
    assert sent[1][1].endswith("[질문]\n나이 기준은?")
    assert [(c["operation"], c["status"]) for c in log.calls] == [("answer_notice", "OK")]


@pytest.mark.anyio
async def test_rejected_answer_is_logged_without_text(caplog) -> None:
    async def model(messages: Any) -> NoticeAnswer:
        return answer("총자산 99,999만원 이하예요.")

    log = start_llm_log()
    with pytest.raises(ValueError):
        await make_notice_llm(RunnableLambda(model), 1)("자산 기준은?", PASSAGES)
    assert log.calls[0]["errorType"] == "INVALID_OUTPUT"
    assert "UNKNOWN_MONEY" in caplog.text
    assert "99,999" not in caplog.text
