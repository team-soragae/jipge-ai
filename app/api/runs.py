"""탭 실행 API. (Part: 에이전트 / 담당: 소민)

화면 탭(S09 지원정책, S10 지역추천)에서 버튼으로 Tool을 바로 실행한다. 채팅을 거치지 않는다.
POST로 실행을 접수하고(202), 실행 이벤트(status → done {resultId})는 GET SSE로 보낸다.
근거: API 명세 v2.0 125·126행.

채팅 턴과 다른 점:
- card·token 이벤트가 없다. 결과는 Spring에 저장하고 done {resultId}만 보낸다.
  화면은 resultId로 Spring에서 결과를 조회해 카드를 그린다.
- Spring 턴 접수 같은 "실행 접수" 내부 API가 없어서 runId는 FastAPI가 만든다.

M1 진행: 목업 결과를 Spring runs/complete로 저장하고 done {resultId}까지 보낸다.
실제 Tool 호출(Tool Adapter)과 JWT 검증은 아직 없다.
"""

import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from ulid import ULID

from app.api.agent import CamelModel
from app.api.streams import EVENTS_TTL_SECONDS, publish_event, read_events
from app.clients import spring
from app.clients.valkey import get_valkey
from app.core.exceptions import ExternalAPIError, JipgeError, NotFoundError
from app.tools.mock_results import load_mock_result

router = APIRouter(tags=["runs"])

logger = logging.getLogger(__name__)

RUN_EVENTS_KEY = "run:{run_id}:events"  # 턴 키 turn:{turn_id}:events와 같은 규칙

# URL의 {tool}로 받을 수 있는 값. 다른 값이 오면 FastAPI가 422를 돌려준다.
# TODO: compare_housing_cost(API 명세 125행)는 목업이 없어 아직 뺐다 (용현 Tool)
TabTool = Literal["recommend_regions", "judge_eligibility"]

# URL의 짧은 이름 → 목업 파일 이름(= Registry Tool 이름, <도메인>_<동작>)
# URL 이름은 결과 저장 이름(results[].tool)과 같다(공통 Tool 계약 7.3절).
TAB_TOOLS: dict[str, str] = {
    "recommend_regions": "housing_recommend_regions",
    "judge_eligibility": "policy_judge_eligibility",
}


class LoginRequiredError(JipgeError):
    """로그인 쿠키가 없거나 읽을 수 없다. 문구는 API 명세 v2.0 오류 코드 표."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "LOGIN_REQUIRED"
    message = "로그인 후 이용할 수 있습니다."


class CreateRunRequest(CamelModel):
    """탭 실행 요청. JSON은 clientRunId·input·isWhatIf."""

    client_run_id: str
    # TODO: Tool별 입력 모델로 검증한다 (Tool Adapter). M1은 받기만 한다.
    input: dict[str, Any]
    is_what_if: bool = False  # 명세에 "?"가 붙은 필드 = 안 보내도 된다


class CreateRunResponse(CamelModel):
    """202 응답. JSON은 runId·eventsUrl."""

    run_id: str
    events_url: str


def subject_from_jwt(jwt: str | None) -> dict[str, str]:
    """쿠키의 세션 JWT에서 회원 ID(sub)를 꺼내 runs/complete의 subject로 만든다.

    [확인] Spring runs/complete는 MEMBER만 받는다(backend #12 전). 명세상 탭 실행은 비회원도 쓴다.
    """
    # TODO(배포 전 필수): JWKS 서명·iss·aud·exp·sid 세션 검증 (backend SessionTokenService 주석)
    #   M1(12/21 결정)은 서명을 확인하지 않고 읽기만 한다. Spring도 M1은 subject를 그대로 믿는다.
    if not jwt:
        raise LoginRequiredError()
    try:
        _, payload, _ = jwt.split(".")  # 헤더.클레임.서명
        padded = payload + "=" * (-len(payload) % 4)  # JWT는 base64 끝의 "="를 뺀다
        claims = json.loads(base64.urlsafe_b64decode(padded))
        member_id = str(claims["sub"])
    # 조각 수가 틀림(ValueError), base64 오류(binascii.Error), JSON 오류(ValueError의 자식),
    # sub 없음(KeyError), claims가 dict가 아님(TypeError). JWT 값은 로그에 남기지 않는다
    except (ValueError, binascii.Error, KeyError, TypeError) as exc:
        raise LoginRequiredError() from exc
    return {"type": "MEMBER", "id": member_id}


async def _run_tool(key: str, tool: str, body: CreateRunRequest, subject: dict[str, str]) -> None:
    """응답 뒤에 실행한다. 목업 결과 → Spring 저장(runs/complete) → done {resultId}.

    done은 저장이 끝난 뒤에만 보낸다. 화면이 그 resultId로 Spring 결과 조회를 하기 때문이다.
    탭 실행에는 턴의 fail 같은 실패 보고 API가 없어서, 실패하면 error 이벤트만 보낸다.
    """
    try:
        # TODO: Tool Adapter를 붙이면 실제 Tool을 body.input으로 실행한다
        output = load_mock_result(TAB_TOOLS[tool])
        result_id = f"res_{ULID()}"
        report = {
            "subject": subject,
            "results": [
                {
                    "resultId": result_id,
                    "tool": tool,
                    "input": body.input,
                    "output": output,
                    "isWhatIf": body.is_what_if,
                }
            ],
        }
        completed = await spring.complete_run(report)
        # Spring은 보낸 resultId를 그대로 돌려준다. 저장된 값을 믿고 응답 쪽을 쓴다
        await publish_event(key, "done", {"resultId": completed["resultIds"][0]})
    except Exception as exc:
        # body.input은 남기지 않는다(소득·자산이 들어올 수 있다, common.md 6절)
        logger.exception("탭 실행 실패 tool=%s", tool)
        await publish_run_error(key, exc)


async def publish_run_error(key: str, exc: Exception) -> None:
    """실행이 실패하면 error 이벤트를 보낸다. 탭 실행과 등기부 분석 진행이 같이 쓴다.

    실행에는 턴의 fail 같은 실패 보고 API가 없어서 error 이벤트만 보낸다.
    오류 코드·문구는 인터페이스 명세 오류 표. Spring 실패만 표에 맞는 코드가 있다.
    """
    if isinstance(exc, (spring.SpringError, ExternalAPIError)):
        error = {
            "code": "UPSTREAM_UNAVAILABLE",
            "detail": "지금은 이 정보를 가져올 수 없어요. 잠시 후 다시 시도해주세요.",
        }
    else:
        # [확인] Tool 계산 실패 코드는 명세에 없다. LLM 실패와 같은 AI_FAILED로 둔다
        error = {
            "code": "AI_FAILED",
            "detail": "답변을 가져오지 못했습니다. 잠시 후 다시 시도해주세요.",
        }
    await publish_event(key, "error", {**error, "retryable": True, "partial": False})


async def start_run(message: str) -> tuple[str, str]:
    """실행 하나를 시작한다. runId를 만들고 첫 status를 Stream에 넣는다. (run_id, key)를 돌려준다.

    탭 실행과 등기부 분석 진행(documents.py)이 같이 쓴다. 202 응답보다 먼저 불러야 한다:
    그래야 화면이 바로 GET /runs/{runId}/events를 열어도 Stream이 있다.
    사용자 확인(subject_from_jwt)은 이 함수보다 먼저 한다. 401이면 Stream을 만들지 않는다.
    """
    # TODO: runId 형식은 명세에 없다 (확인 필요). turnId처럼 run_ + ULID로 둔다.
    run_id = f"run_{ULID()}"
    key = RUN_EVENTS_KEY.format(run_id=run_id)

    # phase TOOL_RUNNING: 인터페이스 명세 4.1 status phase 4종 중 하나. 문구는 명세에 없다
    await publish_event(key, "status", {"phase": "TOOL_RUNNING", "message": message})
    await get_valkey().expire(key, EVENTS_TTL_SECONDS)
    return run_id, key


@router.post(
    "/tools/{tool}/runs",
    status_code=202,
    response_model=CreateRunResponse,
)
async def create_run(
    tool: TabTool,
    body: CreateRunRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> CreateRunResponse:
    """탭 실행을 접수하고 실행 이벤트를 받을 주소를 돌려준다. 로그인 쿠키가 없으면 401."""
    # Stream을 만들기 전에 사용자를 확인한다. 401이면 run:* 키가 생기지 않는다
    jwt = request.cookies.get(spring.get_spring_settings().session_cookie_name)
    subject = subject_from_jwt(jwt)

    run_id, key = await start_run("결과를 계산하고 있어요")
    background_tasks.add_task(_run_tool, key, tool, body, subject)

    return CreateRunResponse(run_id=run_id, events_url=f"/ai/v1/runs/{run_id}/events")


async def require_run_access(run_id: str) -> str:
    """실행 이벤트 Stream이 있는지 확인하고 키를 돌려준다. 없으면 404.

    SSE 응답이 시작되면 상태 코드를 바꿀 수 없어서, 엔드포인트와 따로 두고 시작 전에 404를 낸다.
    """
    # TODO: 인증을 붙이면 본인 실행인지도 여기서 확인한다
    key = RUN_EVENTS_KEY.format(run_id=run_id)
    if not await get_valkey().exists(key):
        raise NotFoundError("실행을 찾을 수 없습니다")
    return key


@router.get("/runs/{run_id}/events", response_class=EventSourceResponse)
async def stream_run_events(
    key: str = Depends(require_run_access),
    last_event_id: str | None = Header(default=None),
) -> AsyncIterator[ServerSentEvent]:
    """실행 이벤트를 SSE로 보낸다. 재연결이면 Last-Event-ID 다음 이벤트부터 보낸다."""
    async for event in read_events(key, last_event_id):
        yield event
