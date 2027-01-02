"""최근 대화를 LLM에 넣을 글로 만드는 테스트. 값은 모두 가상이다."""

from typing import Any

from app.agent.history import MAX_HISTORY_CHARS, MAX_MESSAGE_CHARS, make_history, user_words


def message(role: str, content: str, *cards: str) -> dict[str, Any]:
    components = [
        {"type": "PolicyResultCard", "resultId": "res_1", "fallbackText": c} for c in cards
    ]
    return {"role": role, "content": content, "status": "COMPLETE", "components": components}


def test_messages_are_joined_in_order_with_card_summary() -> None:
    history = make_history(
        [message("USER", "자격 확인해줘"), message("ASSISTANT", "확인했어요.", "판정 결과 2건")]
    )
    assert history == "사용자: 자격 확인해줘\n집게: 확인했어요. 판정 결과 2건"


def test_money_address_and_result_id_are_removed() -> None:
    history = make_history(
        [message("USER", "월급 300만원이고 가상로 12에 살아"), message("ASSISTANT", "네.", "카드")]
    )
    assert "300" not in history and "가상로" not in history and "res_1" not in history


def test_empty_history_is_empty_text() -> None:
    assert make_history(None) == make_history([]) == ""
    # 카드만 있고 요약이 없거나 내용이 빈 메시지는 뺀다
    assert make_history([message("ASSISTANT", "")]) == ""


def test_long_history_drops_oldest_first() -> None:
    history = make_history([message("USER", f"{n}번 " + "가" * 500) for n in range(10)])
    lines = history.splitlines()
    assert len(history) <= MAX_HISTORY_CHARS + len(lines)
    assert lines[-1].startswith("사용자: 9번") and "0번" not in history
    assert all(len(line) <= MAX_MESSAGE_CHARS + len("사용자: ") for line in lines)


def test_user_words_leave_out_assistant() -> None:
    words = user_words([message("USER", "1998년생이야"), message("ASSISTANT", "11개 중 4개")])
    assert "1998" in words and "11" not in words
