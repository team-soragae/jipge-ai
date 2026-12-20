"""탭 실행 API. (Part: 에이전트 / 담당: 소민)

화면 탭(S09 지원정책, S10 지역추천)에서 버튼으로 Tool을 바로 실행한다. 채팅을 거치지 않는다.
POST로 실행을 접수하고(202), 실행 이벤트(status → done {resultId})는 GET SSE로 보낸다.
근거: API 명세 v2.0 125·126행.

채팅 턴과 다른 점:
- card·token 이벤트가 없다. 결과는 Spring에 저장하고 done {resultId}만 보낸다.
  화면은 resultId로 Spring에서 결과를 조회해 카드를 그린다.
- Spring 턴 접수 같은 "실행 접수" 내부 API가 없어서 runId는 FastAPI가 만든다.

M1 진행: POST 접수까지. GET 이벤트 읽기와 가짜 runs/complete → done은 다음 단계에서 붙인다.
"""

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks
from ulid import ULID

from app.api.agent import CamelModel
from app.api.streams import EVENTS_TTL_SECONDS, publish_event
from app.clients.valkey import get_valkey

router = APIRouter(tags=["runs"])

RUN_EVENTS_KEY = "run:{run_id}:events"  # 턴 키 turn:{turn_id}:events와 같은 규칙

# URL의 {tool}로 받을 수 있는 값. 다른 값이 오면 FastAPI가 422를 돌려준다.
# TODO: compare_housing_cost(API 명세 125행)는 목업이 없어 아직 뺐다 (용현 Tool)
TabTool = Literal["recommend_regions", "judge_eligibility"]

# URL의 짧은 이름 → 목업 파일 이름(= Registry Tool 이름, <도메인>_<동작>)
# 다음 단계에서 load_mock_result(TAB_TOOLS[tool])로 쓴다.
TAB_TOOLS: dict[str, str] = {
    "recommend_regions": "housing_recommend_regions",
    "judge_eligibility": "policy_judge_eligibility",
}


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


@router.post(
    "/tools/{tool}/runs",
    status_code=202,
    response_model=CreateRunResponse,
)
async def create_run(
    tool: TabTool, body: CreateRunRequest, background_tasks: BackgroundTasks
) -> CreateRunResponse:
    """탭 실행을 접수하고 실행 이벤트를 받을 주소를 돌려준다."""
    # TODO: runId 형식은 명세에 없다 (확인 필요). turnId처럼 run_ + ULID로 둔다.
    run_id = f"run_{ULID()}"
    key = RUN_EVENTS_KEY.format(run_id=run_id)

    # 202보다 먼저 첫 이벤트를 넣는다. 그래야 화면이 바로 GET을 열어도 Stream이 있다.
    # phase TOOL_RUNNING: 인터페이스 명세 4.1 status phase 4종 중 하나
    status = {"phase": "TOOL_RUNNING", "message": "결과를 계산하고 있어요"}
    await publish_event(key, "status", status)
    await get_valkey().expire(key, EVENTS_TTL_SECONDS)

    # TODO(다음 단계): background_tasks.add_task(_run_tool, key, tool, body)
    #   목업 결과 → 가짜 Spring runs/complete → done {resultId}

    return CreateRunResponse(run_id=run_id, events_url=f"/ai/v1/runs/{run_id}/events")
