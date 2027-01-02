"""보고서 답변 LLM과 답변 검사 테스트. 모델은 가짜이고 모든 값은 합성 데이터다.

실행(jipge-ai 폴더에서): uv run pytest tests/agent/test_report_llm.py -v
"""

from typing import Any

import pytest
from langchain_core.runnables import RunnableLambda

from app.agent.prompts import REPORT_PROMPT
from app.agent.report_llm import LawNote, ReportAnswer, check_answer, make_material, make_report_llm
from app.core.llm_log import start_llm_log

DATA = {
    "source_result_id": "res_SECRET",
    "address_masked": "마포구 월드컵로",
    "overall_level_label": "확인 필요",
    "summary": "확인이 필요한 항목이 1건 있어요.",
    "findings": [
        {
            "title": "근저당",
            "level_label": "확인 필요",
            "reason_code": "CONTRACT_MORTGAGE_EXISTS",
            "explanation": "채권최고액은 모두 240,000,000원입니다.",
            "evidence": [],
            "action": "실제 잔액을 확인하세요.",
        }
    ],
    "unchecked_items": [],
}
LAWS = [
    {
        "chunk_id": "chunk_SECRET",
        "law_name": "주택임대차보호법",
        "article": article,
        "title": "보증금",
        "text": "임차인은 보증금을 변제받을 권리가 있다.",
        "url": "https://www.law.go.kr/example",
        "score": 0.98765,
    }
    for article in ("제3조의2", "제8조")
]
GOOD = ReportAnswer(
    laws=[LawNote(number=1, explanation="제3조의2는 보증금을 변제받을 권리를 정해요.")],
    answer="채권최고액이 240,000,000원이에요.",
)


def test_material_leaves_out_internal_values() -> None:
    material = make_material(DATA, LAWS)
    assert "240,000,000원" in material
    for hidden in ("SECRET", "CONTRACT_MORTGAGE_EXISTS", "0.98765"):
        assert hidden not in material


def test_material_summary_does_not_point_to_report_screen() -> None:
    data = {**DATA, "summary": '아래 "등기부만으로 확인할 수 없는 항목"은 따로 확인해 주세요.'}
    assert "아래" not in make_material(data, LAWS)


def test_law_is_chosen_before_answer_is_written() -> None:
    assert list(ReportAnswer.model_json_schema()["properties"]) == ["laws", "answer"]


def test_good_answer_passes() -> None:
    check_answer(GOOD, make_material(DATA, LAWS), LAWS)


@pytest.mark.parametrize(
    "answer",
    [
        "계약을 해도 되는지 대신 판단할 수 없어요.",
        "계약하면 안 되는지는 보고서로 알 수 없어요.",
        "계약해도 괜찮은지 말씀드릴 수 없어요.",
    ],
)
def test_refusing_to_judge_contract_passes(answer: str) -> None:
    result = ReportAnswer(laws=[], answer=answer)
    check_answer(result, make_material(DATA, LAWS), LAWS)


@pytest.mark.parametrize(
    ("answer", "law_numbers", "reason"),
    [
        (" ", [], "EMPTY"),
        ("근저당이 있어요.", [3], "UNKNOWN_LAW"),
        ("근저당이 있어요.", [0], "UNKNOWN_LAW"),
        ("이 집은 안전해요.", [], "BANNED_EXPRESSION"),
        ("계약해도 괜찮아요.", [], "BANNED_EXPRESSION"),
        ("계약을 해도 됩니다.", [], "BANNED_EXPRESSION"),
        ("계약하시면 안 돼요.", [], "BANNED_EXPRESSION"),
        ("계약하지 마세요.", [], "BANNED_EXPRESSION"),
        ("채권최고액이 2억 4천만 원이에요.", [], "CHANGED_MONEY"),
        ("제8조에 따라 받아요.", [1], "UNSELECTED_ARTICLE"),
        ("채권최고액이 250,000,000원이에요.", [], "UNKNOWN_NUMBER"),
    ],
)
def test_bad_answer_is_rejected(answer: str, law_numbers: list[int], reason: str) -> None:
    notes = [LawNote(number=number, explanation="보증금 조항이에요.") for number in law_numbers]
    result = ReportAnswer(laws=notes, answer=answer)
    with pytest.raises(ValueError, match=reason):
        check_answer(result, make_material(DATA, LAWS), LAWS)


@pytest.mark.parametrize(
    ("explanation", "reason"),
    [
        ("", "EMPTY"),
        ("이 조항이 있으면 안전해요.", "BANNED_EXPRESSION"),
        ("제8조와 같은 내용이에요.", "UNSELECTED_ARTICLE"),
        ("99일 안에 신청해요.", "UNKNOWN_NUMBER"),
    ],
)
def test_bad_law_explanation_is_rejected(explanation: str, reason: str) -> None:
    result = ReportAnswer(
        laws=[LawNote(number=1, explanation=explanation)], answer="근저당이 있어요."
    )
    with pytest.raises(ValueError, match=reason):
        check_answer(result, make_material(DATA, LAWS), LAWS)


@pytest.mark.anyio
async def test_llm_sends_material_and_records_call() -> None:
    sent: list[Any] = []

    async def model(messages: Any) -> ReportAnswer:
        sent.extend(messages)
        return GOOD

    log = start_llm_log()
    assert await make_report_llm(RunnableLambda(model), 1)("왜 위험해?", DATA, LAWS) == GOOD
    assert sent[0] == ("system", REPORT_PROMPT)
    assert sent[1][1].endswith("[질문]\n왜 위험해?")
    assert [(c["operation"], c["status"]) for c in log.calls] == [("answer_report", "OK")]


@pytest.mark.anyio
async def test_rejected_answer_is_recorded_as_invalid() -> None:
    async def model(messages: Any) -> ReportAnswer:
        return ReportAnswer(laws=[], answer="안전해요.")

    log = start_llm_log()
    with pytest.raises(ValueError):
        await make_report_llm(RunnableLambda(model), 1)("왜 위험해?", DATA, LAWS)
    assert log.calls[0]["errorType"] == "INVALID_OUTPUT"
