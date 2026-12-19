"""Agent 대화 API. (Part: 에이전트 / 담당: 소민)

턴을 접수하고(POST), 턴 이벤트를 SSE로 보낸다(GET). 이벤트는 Valkey Streams를 거친다.
지금은 echo 단계다. Spring 턴 접수·Agent 실행 없이 받은 메시지를 그대로 돌려준다.
"""

import json
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel
from ulid import ULID

from app.clients.valkey import get_valkey

router = APIRouter(tags=["agent"])

TURN_EVENTS_KEY = "turn:{turn_id}:events"
TURN_EVENTS_TTL_SECONDS = 600  # 재연결 대비 보관 10분 (인터페이스 명세 4.4)


class CamelModel(BaseModel):
    """JSON은 camelCase, Python 필드는 snake_case로 쓰는 공통 부모."""

    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True)


class MessageInput(CamelModel):
    """일반 질문 입력. onboarding·action 입력은 아직 받지 않는다(API 명세 input 형식)."""

    type: Literal["message"]
    text: str


class CreateTurnRequest(CamelModel):
    client_message_id: str
    input: MessageInput


class CreateTurnResponse(CamelModel):
    turn_id: str
    events_url: str


@router.post(
    "/conversations/{conversation_id}/turns",
    status_code=202,
    response_model=CreateTurnResponse,
)
async def create_turn(conversation_id: str, body: CreateTurnRequest) -> CreateTurnResponse:
    """턴을 접수하고 echo 이벤트(status → token → done)를 Stream에 넣는다."""
    # TODO: Spring 턴 접수(/internal/v1/conversations/{id}/turns) 연결 후 응답의 turnId를 쓴다
    turn_id = f"t_{ULID()}"
    key = TURN_EVENTS_KEY.format(turn_id=turn_id)

    events: list[tuple[str, dict[str, Any]]] = [
        ("status", {"phase": "STARTED", "message": "답변을 준비하고 있어요"}),
        ("token", {"text": body.input.text}),
        ("done", {"assistantMessageId": "echo", "stateVersion": 0}),
    ]

    valkey = get_valkey()
    for event, data in events:
        await valkey.xadd(key, {"event": event, "data": json.dumps(data, ensure_ascii=False)})
    await valkey.expire(key, TURN_EVENTS_TTL_SECONDS)

    return CreateTurnResponse(turn_id=turn_id, events_url=f"/ai/v1/turns/{turn_id}/events")
