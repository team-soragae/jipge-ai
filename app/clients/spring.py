"""Spring 내부 API 클라이언트 (M1: 가짜). (Part: 에이전트 / 담당: 소민)

FastAPI는 무상태다. 매 턴 Spring 턴 접수로 맥락(state 등)을 받고, 완료 보고로 결과를 돌려준다.
M1은 HTTP 없이 같은 모양의 dict를 돌려주는 가짜 함수다(API 명세 v2.0 「Spring 내부 API」 표).
진짜 응답도 JSON dict이고 호출은 await가 필요하다. 그래서 반환 모양과 async를 지금부터 맞춰 두고,
현식 내부 API가 나오면 함수 이름·인자·반환 모양은 그대로 두고 안쪽만 httpx 호출로 바꾼다.
"""

from typing import Any

from ulid import ULID

# 새 대화의 state. 최상위 키 5개(상태 설계서 3.1절)
# TODO: state를 고치는 코드가 생기면 상수가 바뀌지 않게 copy.deepcopy로 넘긴다
EMPTY_STATE = {
    "conditions": {},
    "shownResults": [],
    "pendingQuestion": None,
    "summary": None,
    "profileSaveAsked": False,
}


async def accept_turn(
    conversation_id: str, client_message_id: str, input_: dict[str, Any]
) -> dict[str, Any]:
    """POST /internal/v1/conversations/{id}/turns 대신. 응답 모양만 같다."""
    # TODO: httpx로 바꾸고 서비스 토큰·사용자 JWT를 붙인다(API 명세 149행)
    return {
        "turnId": f"t_{ULID()}",
        "userMessageId": f"msg_{ULID()}",
        "turnToken": "fake-turn-token",  # 가짜. 완료·실패 보고 때 쓴다
        "subject": None,  # TODO: 형식이 명세에 없다. 현식 확인
        "profile": None,  # 비회원처럼
        "stateVersion": 0,
        "state": EMPTY_STATE,
        "recentMessages": [],
    }


async def complete_turn(turn_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """POST /internal/v1/turns/{turnId}/complete 대신."""
    # TODO: httpx로 바꾸고, 409 STATE_VERSION_CONFLICT 처리
    return {
        "assistantMessageId": f"msg_{ULID()}",
        "stateVersion": report["baseStateVersion"] + 1,  # Spring이 저장하며 1 올린다
    }


async def fail_turn(turn_id: str, report: dict[str, Any]) -> None:
    """POST /internal/v1/turns/{turnId}/fail 대신. 가짜는 아무것도 하지 않는다."""
    # TODO: httpx로 바꾼다
    return None
