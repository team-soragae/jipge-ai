"""최근 대화를 LLM에 넣을 글로 만든다. (Part: 에이전트 / 담당: 소민)

저장은 Spring이 하고, 턴을 접수할 때 최근 5턴을 recentMessages로 준다(상태 설계서 7절).
금액, 주소, 긴 번호는 빼고 메시지마다 길이를 자른다. resultId 같은 내부 값은 넣지 않는다.
"""

from typing import Any

from app.agent.report_text import hide_private

SPEAKERS = {"USER": "사용자", "ASSISTANT": "집게"}
# [확인] 처음 정한 값이다. 길이를 바꿔 가며 비교하지 않았다
MAX_MESSAGE_CHARS = 200
MAX_HISTORY_CHARS = 1500


def make_history(recent_messages: list[dict[str, Any]] | None) -> str:
    """ "사용자: …", "집게: …" 줄을 오래된 순으로 잇는다. 대화가 없으면 빈 글이다.

    전체가 길면 오래된 메시지부터 뺀다.
    """
    lines: list[str] = []
    left = MAX_HISTORY_CHARS
    for message in reversed(recent_messages or []):
        line = _describe(message)
        if line is None:
            continue
        if len(line) > left:
            break
        lines.append(line)
        left -= len(line)
    return "\n".join(reversed(lines))


def user_words(recent_messages: list[dict[str, Any]] | None) -> str:
    """최근 대화에서 사용자가 한 말만 모은다. 답에 쓴 숫자가 사용자가 말한 것인지 볼 때 쓴다."""
    return make_history([m for m in recent_messages or [] if m.get("role") == "USER"])


def _describe(message: dict[str, Any]) -> str | None:
    speaker = SPEAKERS.get(message.get("role") or "")
    # 카드는 요약 문장만 온다. 무엇을 보여 줬는지 알 수 있게 글 뒤에 붙인다
    cards = [c.get("fallbackText") or "" for c in message.get("components") or []]
    text = hide_private(" ".join([message.get("content") or "", *cards]))[:MAX_MESSAGE_CHARS]
    return f"{speaker}: {text}" if speaker and text else None
