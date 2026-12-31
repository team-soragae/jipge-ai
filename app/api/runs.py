"""탭 실행 API. (Part: 에이전트 / 담당: 소민)

화면 탭(S09 지원정책, S10 지역추천)에서 버튼으로 Tool을 바로 실행한다. 채팅을 거치지 않는다.
POST로 실행을 접수하고(202), 실행 이벤트(status → done {resultId})는 GET SSE로 보낸다.
근거: API 명세 v2.0 125·126행.

채팅 턴과 다른 점:
- card·token 이벤트가 없다. 결과는 Spring에 저장하고 done {resultId}만 보낸다.
  화면은 resultId로 Spring에서 결과를 조회해 카드를 그린다.
- Spring 실행 접수(POST /internal/v1/runs)는 사용자 확인과 실행 토큰 발급만 한다.
  runId는 FastAPI가 만든다.

채팅과 같은 run_tool로 실제 Tool을 실행한다. 세션 JWT는 JWKS로 검증한다(auth.verify_session_jwt).
"""

import logging
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from ulid import ULID

from app.agent.result_text import ask_missing, explain_error
from app.agent.tool_inputs import housing_form_to_conditions
from app.agent.tool_runner import run_tool, today_kst
from app.api.agent import CamelModel
from app.api.auth import LoginRequiredError, verify_session_jwt
from app.api.streams import EVENTS_TTL_SECONDS, publish_event, read_events
from app.clients import spring
from app.clients.valkey import get_valkey
from app.core.exceptions import ExternalAPIError, JipgeError, NotFoundError

router = APIRouter(tags=["runs"])

logger = logging.getLogger(__name__)

RUN_EVENTS_KEY = "run:{run_id}:events"  # 턴 키 turn:{turn_id}:events와 같은 규칙

# URL의 {tool}로 받을 수 있는 값. 다른 값이 오면 FastAPI가 422를 돌려준다.
# TODO: compare_housing_cost(API 명세 125행)는 Tool이 없어 아직 뺐다 (용현 Tool)
TabTool = Literal["recommend_regions", "judge_eligibility"]

# URL의 짧은 이름 → Registry Tool 이름(<도메인>_<동작>)
# URL 이름은 결과 저장 이름(results[].tool)과 같다(공통 Tool 계약 7.3절).
TAB_TOOLS: dict[str, str] = {
    "recommend_regions": "housing_recommend_regions",
    "judge_eligibility": "policy_judge_eligibility",
}


class CreateRunRequest(CamelModel):
    """탭 실행 요청. JSON은 clientRunId·input·isWhatIf."""

    client_run_id: str
    # 지역추천은 Tool 입력 이름(workAddress), 지원정책은 state 묶음(income.…)으로 온다
    # [확인] API 명세에 형식이 없다. 화면(RegionPage, PolicyPage)이 보내는 모양을 따른다
    input: dict[str, Any]
    is_what_if: bool = False  # 명세에 "?"가 붙은 필드 = 안 보내도 된다


class CreateRunResponse(CamelModel):
    """202 응답. JSON은 runId·eventsUrl."""

    run_id: str
    events_url: str


async def subject_from_jwt(token: str | None) -> dict[str, str]:
    """쿠키의 세션 JWT를 검증하고 회원 ID(sub)로 runs/complete의 subject를 만든다.

    쿠키 없음 → 401 LOGIN_REQUIRED, 검증 실패 → 401 SESSION_EXPIRED, JWKS 못 받음 → 503.
    [확인] Spring runs/complete는 MEMBER만 받는다(backend #12 전). 명세상 탭 실행은 비회원도 쓴다.
    """
    if not token:
        raise LoginRequiredError()
    claims = await verify_session_jwt(token)  # sub는 필수 클레임이라 여기서 없을 수 없다
    return {"type": "MEMBER", "id": str(claims["sub"])}


async def _run_tool(key: str, tool: str, body: CreateRunRequest, accepted: dict[str, Any]) -> None:
    """응답 뒤에 실행한다. Tool 실행 → Spring 저장(runs/complete) → done {resultId}.

    accepted는 Spring 실행 접수 응답이다. subject와 runToken을 저장할 때 그대로 돌려준다.
    done은 저장이 끝난 뒤에만 보낸다. 화면이 그 resultId로 Spring 결과 조회를 하기 때문이다.
    탭 실행에는 턴의 fail 같은 실패 보고 API가 없어서, 실패하면 error 이벤트만 보낸다.
    """
    try:
        conditions = body.input
        if tool == "recommend_regions":
            conditions = housing_form_to_conditions(body.input)
        run = await run_tool(TAB_TOOLS[tool], conditions, today_kst())
        if not run.called:
            # 저장할 결과가 없어 done을 보낼 수 없다. 무엇이 빠졌는지 알린다
            text = ask_missing(run.result["missing_fields"], in_chat=False)
            await publish_input_error(key, "VALIDATION_FAILED", text)
            return
        result_id = f"res_{ULID()}"
        report = {
            "subject": accepted["subject"],
            "results": [
                {
                    "resultId": result_id,
                    "tool": tool,
                    "input": run.saved_input,  # 소득·자산은 없다
                    "output": run.result,
                    "isWhatIf": body.is_what_if,
                }
            ],
        }
        completed = await spring.complete_run(report, accepted["runToken"])
        # Spring은 보낸 resultId를 그대로 돌려준다. 저장된 값을 믿고 응답 쪽을 쓴다
        await publish_event(key, "done", {"resultId": completed["resultIds"][0]})
    except JipgeError as exc:
        text = explain_error(exc, in_chat=False)
        if text is None:
            logger.exception("탭 실행 실패 tool=%s", tool)
            await publish_run_error(key, exc)
        else:
            code = "VALIDATION_FAILED" if exc.code == "INVALID_CONDITION" else exc.code
            await publish_input_error(key, code, text)
    except Exception as exc:
        # body.input은 남기지 않는다(소득·자산이 들어올 수 있다, common.md 6절)
        logger.exception("탭 실행 실패 tool=%s", tool)
        await publish_run_error(key, exc)


async def publish_input_error(key: str, code: str, detail: str) -> None:
    """입력을 고치면 되는 오류. 같은 입력으로 다시 해도 실패하므로 retryable은 false다."""
    error = {"code": code, "detail": detail, "retryable": False, "partial": False}
    await publish_event(key, "error", error)


async def publish_run_error(key: str, exc: Exception) -> None:
    """실행이 실패하면 error 이벤트를 보낸다. 탭 실행과 등기부 분석 진행이 같이 쓴다.

    실행에는 턴의 fail 같은 실패 보고 API가 없어서 error 이벤트만 보낸다.
    오류 코드·문구는 인터페이스 명세 오류 표를 따른다.
    """
    no_data = isinstance(exc, JipgeError) and exc.code == "UPSTREAM_UNAVAILABLE"
    if no_data or isinstance(exc, (spring.SpringError, ExternalAPIError)):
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
    token = request.cookies.get(spring.get_spring_settings().session_cookie_name)
    await subject_from_jwt(token)
    # 실행 토큰을 받는다. 약관 동의 전이면 Spring이 403을 주고 그대로 화면에 간다
    accepted = await spring.accept_run(token)

    run_id, key = await start_run("결과를 계산하고 있어요")
    background_tasks.add_task(_run_tool, key, tool, body, accepted)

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
