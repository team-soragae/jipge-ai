"""Agent 대화 API. (Part: 에이전트 / 담당: 소민)

턴을 접수하고(POST), 턴 이벤트를 SSE로 보낸다(GET). 이벤트는 Valkey Streams를 거친다.
M1은 키워드로 Task를 고르고 목업 Tool 결과로 카드를 보낸다. Spring 연결·LLM은 아직 없다.
"""

import json
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel
from ulid import ULID

from app.agent.cards import build_policy_card, build_region_card
from app.agent.intent import TaskName, classify_task
from app.clients.valkey import get_valkey
from app.core.exceptions import NotFoundError
from app.tools.mock_results import load_mock_result

router = APIRouter(tags=["agent"])

TURN_EVENTS_KEY = "turn:{turn_id}:events"
TURN_EVENTS_TTL_SECONDS = 600  # 재연결 대비 보관 10분 (인터페이스 명세 4.4)
XREAD_BLOCK_MS = 3000  # 새 이벤트를 기다리는 시간. 클라이언트 socket_timeout(5초)보다 짧아야 한다
END_EVENTS = {"done", "error"}  # 이 이벤트를 보내면 스트림을 닫는다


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


# Task별 목업 Tool 이름, 카드 함수, 카드 뒤에 보낼 고정 문장(M1 임시)
# 수치는 카드에만 둔다. 문장에는 넣지 않는다(NFR-014).
TASK_HANDLERS: dict[TaskName, tuple[str, Callable[[dict[str, Any]], dict[str, Any]], str]] = {
    TaskName.RECOMMEND_REGIONS: (
        "housing_recommend_regions",
        build_region_card,
        "조건에 맞는 지역을 찾았어요. 카드에서 시세와 통근 시간을 확인해 보세요.",
    ),
    TaskName.JUDGE_ELIGIBILITY: (
        "policy_judge_eligibility",
        build_policy_card,
        "지원정책 자격을 확인했어요. 카드에서 조건별 결과를 확인해 보세요.",
    ),
}
UNSUPPORTED_TEXT = (
    "지금은 지역 추천과 지원정책 자격 확인을 도와드릴 수 있어요. "
    "등기부 분석은 위험분석 화면에서 등기부를 올리면 할 수 있어요."
)


def _card_event(card: dict[str, Any]) -> dict[str, Any]:
    """Card Adapter 결과에 Runtime 필드를 붙여 card 이벤트 data를 만든다(인터페이스 명세 6.1절)."""
    return {
        "componentId": f"cmp_{ULID()}",
        "type": card["type"],
        # TODO: 결과 저장(analysis_results)을 붙이면 저장한 결과의 ID를 쓴다. 지금은 M1 임시값
        "resultId": f"res_{ULID()}",
        "schemaVersion": card["schemaVersion"],
        "props": card["props"],
        "supersedes": [],
        "fallbackText": card["fallbackText"],
    }


@router.post(
    "/conversations/{conversation_id}/turns",
    status_code=202,
    response_model=CreateTurnResponse,
)
async def create_turn(conversation_id: str, body: CreateTurnRequest) -> CreateTurnResponse:
    """턴을 접수하고 이벤트(status → card → token → done)를 Stream에 넣는다.

    지원하지 않는 질문이면 card 없이 안내 token만 보낸다.
    """
    # TODO: Spring 턴 접수(/internal/v1/conversations/{id}/turns) 연결 후 응답의 turnId를 쓴다
    turn_id = f"t_{ULID()}"
    key = TURN_EVENTS_KEY.format(turn_id=turn_id)

    events: list[tuple[str, dict[str, Any]]] = [
        ("status", {"phase": "STARTED", "message": "답변을 준비하고 있어요"}),
    ]
    task = classify_task(body.input.text)
    if task is None:
        events.append(("token", {"text": UNSUPPORTED_TEXT}))
    else:
        tool_name, build_card, text = TASK_HANDLERS[task]
        card = build_card(load_mock_result(tool_name))
        events.append(("card", _card_event(card)))
        events.append(("token", {"text": text}))
    # TODO: Spring 완료 보고를 붙이면 assistantMessageId·stateVersion을 그 응답 값으로 바꾼다
    events.append(("done", {"assistantMessageId": "echo", "stateVersion": 0}))

    valkey = get_valkey()
    for event, data in events:
        await valkey.xadd(key, {"event": event, "data": json.dumps(data, ensure_ascii=False)})
    await valkey.expire(key, TURN_EVENTS_TTL_SECONDS)

    return CreateTurnResponse(turn_id=turn_id, events_url=f"/ai/v1/turns/{turn_id}/events")


async def require_turn_access(turn_id: str) -> str:
    """턴 이벤트 Stream이 있는지 확인하고 키를 돌려준다. 없으면 404.

    SSE 응답이 시작된 뒤에는 상태 코드를 바꿀 수 없다.
    그래서 엔드포인트보다 먼저 도는 의존성(Depends)에서 확인한다.
    """
    # TODO: 인증을 붙이면 본인 턴인지도 여기서 확인한다
    key = TURN_EVENTS_KEY.format(turn_id=turn_id)
    if not await get_valkey().exists(key):
        raise NotFoundError("턴을 찾을 수 없습니다")
    return key


@router.get("/turns/{turn_id}/events", response_class=EventSourceResponse)
async def stream_turn_events(
    key: str = Depends(require_turn_access),
    last_event_id: str | None = Header(default=None),
) -> AsyncIterator[ServerSentEvent]:
    """Stream의 이벤트를 SSE로 보낸다. 재연결이면 Last-Event-ID 다음 이벤트부터 보낸다."""
    last_id = last_event_id or "0"
    valkey = get_valkey()

    while True:
        result = await valkey.xread({key: last_id}, block=XREAD_BLOCK_MS)
        if not result:
            continue

        _, entries = result[0]
        for entry_id, fields in entries:
            yield ServerSentEvent(id=entry_id, event=fields["event"], raw_data=fields["data"])
            last_id = entry_id
            if fields["event"] in END_EVENTS:
                return
