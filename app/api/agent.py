"""Agent 대화 API. (Part: 에이전트 / 담당: 소민)

턴을 접수하고(POST), 턴 이벤트를 SSE로 보낸다(GET). 이벤트는 Valkey Streams를 거친다.
Gemini로 Task를 고르고(실패하면 키워드) 대화 조건으로 Tool을 실행해 카드를 보낸다.
Spring 내부 API(턴 접수·완료·실패)는 진짜로 부른다. 회원 JWT나 비회원 ID는 쿠키에서 꺼내 넘긴다.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from ulid import ULID

from app.agent.cards import (
    build_notice_card,
    build_policy_card,
    build_region_card,
    build_risk_input_card,
)
from app.agent.chain import (
    NO_REGION_TEXT,
    NOTICES_FAILED_TEXT,
    WAIT_REGION_TEXT,
    choose_districts,
    describe_districts,
    explain_not_done,
    order_tasks,
    wants_region_notices,
)
from app.agent.condition_text import add_condition_text, describe_start
from app.agent.conditions import (
    apply_start_conditions,
    conditions_for_tool,
    drop_conditions,
    drop_guessed_size,
    update_state,
)
from app.agent.follow_up import (
    SAME_NOTICES_TEXT,
    ask_if_change,
    continue_region,
    explain_unused_rent,
    follows_region_card,
    last_card,
    repeats_notice_card,
)
from app.agent.general_llm import compose_general, get_general_llm
from app.agent.intent import Intent, TaskName, extract_intent
from app.agent.intent_llm import get_intent_llm, require_intent_key_in_prod
from app.agent.llm_limit import LLMCallBlockedError
from app.agent.notice_llm import add_rank, get_notice_llm
from app.agent.notice_text import (
    NO_PASSAGE_TEXT,
    SEARCH_TOP_K,
    ask_which_notice,
    choose_passages,
    compose_notice_answer,
    make_question,
    point_to_source,
    points_to_notice,
    shown_titles,
)
from app.agent.pending import (
    DECLINED_TEXT,
    is_offer,
    make_offer,
    make_pending,
    read_as_current_home,
    resume_task,
    says_no,
)
from app.agent.policy_questions import choose_questions
from app.agent.report_llm import get_report_llm
from app.agent.report_text import (
    NO_REPORT_TEXT,
    choose_sections,
    compose_answer,
    describe_report,
    find_report_id,
    hide_private,
)
from app.agent.result_text import (
    ask_again,
    ask_missing,
    describe_result,
    explain_error,
    has_asked_notices,
    offer_after_notices,
    rejected_paths,
)
from app.agent.service_area import OUTSIDE_TEXT, SEOUL_ONLY_TEXT, asks_outside_seoul
from app.agent.spoken_district import fill_notice_districts
from app.agent.start_conditions import StartConditions
from app.agent.tool_runner import (
    ToolRun,
    get_risk_report,
    run_tool,
    search_law,
    search_notice_text,
    today_kst,
)
from app.agent.trace import TurnTrace
from app.agent.what_if import (
    ASK_SUPPOSED_TEXT,
    describe_what_if,
    find_supposed,
    to_what_if_card,
    treat_as_what_if,
)
from app.api.auth import client_ip, owner_of, require_event_owner, user_cookies
from app.api.streams import publish_event, read_events, start_events, wait_for_events
from app.clients import spring
from app.clients.jwks import UpstreamUnavailableError
from app.core.exceptions import JipgeError
from app.core.llm_log import start_llm_log

# 앱을 켤 때 이 파일을 불러오므로, 운영에서 키가 없으면 여기서 시작을 멈춘다
require_intent_key_in_prod()

router = APIRouter(tags=["agent"])

TURN_EVENTS_KEY = "turn:{turn_id}:events"
TOKEN_DELAY_SECONDS = 0.05  # token 사이 쉬는 시간. 화면에서 글자가 흐르는 속도
# 답변 하나에서 쉬는 시간의 합. 공고 원문처럼 긴 답변은 더 빨리 흐르게 한다
MAX_TOTAL_DELAY_SECONDS = 3.0

logger = logging.getLogger(__name__)


class CamelModel(BaseModel):
    """JSON은 camelCase, Python 필드는 snake_case로 쓰는 공통 부모."""

    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True)


class MessageInput(CamelModel):
    """일반 질문 입력."""

    type: Literal["message"]
    text: str


class OnboardingInput(CamelModel):
    """새 대화 시작 카드 제출(REQ-011). 버전이 다르면 Spring이 409를 준다."""

    type: Literal["onboarding"]
    conditions: StartConditions
    expected_state_version: int


# type 값으로 어느 입력인지 고른다. action 입력은 아직 받지 않는다(인터페이스 명세 3.2절)
TurnInput = Annotated[MessageInput | OnboardingInput, Field(discriminator="type")]


class CreateTurnRequest(CamelModel):
    client_message_id: str
    input: TurnInput


class CreateTurnResponse(CamelModel):
    turn_id: str
    events_url: str


# Task별 Tool 이름과 카드 함수. 카드 앞에 보낼 문장은 result_text.py가 결과에 맞게 고른다
TASK_HANDLERS: dict[TaskName, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
    TaskName.RECOMMEND_REGIONS: ("housing_recommend_regions", build_region_card),
    TaskName.JUDGE_ELIGIBILITY: ("policy_judge_eligibility", build_policy_card),
    # 같은 Tool에 가정값을 더해 부른다. 카드와 문장은 what_if.py가 바꾼다
    TaskName.SIMULATE_ELIGIBILITY: ("policy_judge_eligibility", build_policy_card),
    TaskName.FIND_NOTICES: ("policy_search_notices", build_notice_card),
}

# 완료·실패 보고 results[].tool에 넣는 저장 이름. Tool 함수 이름과 다르다
# (공통 Tool 계약 7.3절, 테이블 정의서 analysis_results.tool)
RESULT_TOOL_NAMES: dict[str, str] = {
    "housing_recommend_regions": "recommend_regions",
    "policy_judge_eligibility": "judge_eligibility",
    "policy_search_notices": "search_notices",
}
# AI 작업(의도 추출 → Tool → 카드 → 문장)에 쓸 수 있는 시간(NFR-015, D-37)
TURN_TIMEOUT_SECONDS = 120.0
# 턴이 실패했을 때 보내는 (code, 화면 문구). 인터페이스 명세 5.1 오류 표
TIMEOUT_ERROR = ("TIMEOUT", "처리 시간이 길어져 작업을 멈췄어요. 다시 시도해주세요.")
AI_FAILED_ERROR = ("AI_FAILED", "답변을 가져오지 못했습니다. 잠시 후 다시 시도해주세요.")
# 하루 LLM 호출 상한에 걸렸을 때. 따로 정한 코드가 없어 "LLM 응답 없음"과 같은 코드를 쓴다
UNAVAILABLE_ERROR = (UpstreamUnavailableError.code, UpstreamUnavailableError.message)
UNSUPPORTED_TEXT = (
    "지금은 지역 추천, 지원정책 자격 확인, 공고 찾기와 공고 내용 확인, "
    "등기부 위험분석을 도와드릴 수 있어요."
)
RISK_INPUT_TEXT = (
    "카드에 주소와 보증금을 입력하고 등기부를 올려 주세요. "
    "지금은 글자가 들어 있는 PDF만 읽을 수 있어요."
)
RISK_LOGIN_TEXT = "등기부 위험분석은 로그인한 뒤에 이용할 수 있어요."


def _card_event(card: dict[str, Any], *, has_result: bool = True) -> dict[str, Any]:
    """Card Adapter 결과에 Runtime 필드를 붙여 card 이벤트 data를 만든다(인터페이스 명세 6.1절).

    입력 카드는 보여 줄 결과가 없다. 결과 없이 ID만 보내면 Spring이 완료 보고를 거절한다.
    """
    return {
        "componentId": f"cmp_{ULID()}",
        "type": card["type"],
        # 이 ID로 완료 보고 results[]에 Tool 결과를 함께 보낸다. Spring이 이 ID로 저장한다
        "resultId": f"res_{ULID()}" if has_result else None,
        "schemaVersion": card["schemaVersion"],
        "props": card["props"],
        "supersedes": [],
        "fallbackText": card["fallbackText"],
    }


def _split_tokens(text: str) -> list[str]:
    """문장을 단어 조각으로 나눈다. 조각을 다 붙이면 원래 문장이 된다."""
    words = text.split(" ")
    return [word + " " for word in words[:-1]] + [words[-1]]


def _token_delay(count: int) -> float:
    """token 하나를 보내기 전에 쉬는 시간. 합이 MAX_TOTAL_DELAY_SECONDS를 넘지 않게 줄인다."""
    return min(TOKEN_DELAY_SECONDS, MAX_TOTAL_DELAY_SECONDS / count)


async def _answer_message(
    turn: dict[str, Any],
    text: str,
    components: list[dict[str, Any]],
    results: list[dict[str, Any]],
    trace: TurnTrace,
) -> tuple[str, dict[str, Any]]:
    """질문의 의도대로 Tool을 실행해 card를 만들고, (답변, 저장할 state)를 돌려준다.

    card는 답변 글 뒤에 _run_turn이 보낸다. 만든 card와 결과는 components·results에, 실행 기록은
    trace에 넣는다. 도중에 실패해도 실패 보고에 남기 위해서다.
    """
    saved_state = turn["state"]
    trace.stage = "INTENT"
    intent = await extract_intent(text, get_intent_llm())
    trace.intent = trace.final_intent = intent
    trace.stage = "ANSWER"
    if follows_region_card(turn.get("recentMessages")):
        question = ask_if_change(text, intent)
        if question:
            return question, saved_state
        # 조건을 저장하기 전에 정한다. 작업이 없으면 조건도 저장하지 않는다
        intent = trace.final_intent = continue_region(intent)
    pending = saved_state.get("pendingQuestion")
    intent = read_as_current_home(intent, pending, text)
    intent = order_tasks(treat_as_what_if(resume_task(intent, pending, text)))
    intent = trace.final_intent = fill_notice_districts(text, intent)
    if is_offer(pending):
        if intent.task is None and says_no(text):
            return DECLINED_TEXT, {**saved_state, "pendingQuestion": None}
        pending = None  # 제안은 바로 다음 답만 받는다. 한참 뒤의 "응"에 실행하지 않는다
    elif pending and intent.task not in (None, pending["task"]):
        pending = None  # 다른 작업을 말했다. 앞 질문의 답을 더 기다리지 않는다
    intent = trace.final_intent = drop_guessed_size(intent, saved_state, text)
    # 이번에 말한 조건을 먼저 합친다. Tool 결과와 저장하는 조건이 같아야 한다
    state = update_state(saved_state, text, intent)
    supposed = find_supposed(intent) if intent.task == TaskName.SIMULATE_ELIGIBILITY else {}
    handler = None if intent.task is None else TASK_HANDLERS.get(intent.task)
    outside = with_seoul = False
    if intent.task == TaskName.FIND_NOTICES:
        outside, with_seoul = asks_outside_seoul(text, intent)
    if outside and not with_seoul:
        answer = OUTSIDE_TEXT
        pending = make_offer(TaskName.FIND_NOTICES)
    elif intent.task == TaskName.SEARCH_NOTICE_TEXT:
        answer = await _answer_notice_text(turn, text, intent, trace)
    elif intent.task == TaskName.SIMULATE_ELIGIBILITY and not supposed:
        answer = ASK_SUPPOSED_TEXT
    elif intent.task == TaskName.START_RISK_ANALYSIS:
        answer = await _start_risk_analysis(turn, components)
    elif intent.task == TaskName.ASK_RISK_REPORT:
        answer = await _answer_risk_report(turn, text, trace)
    elif handler is None:
        answer = ask_again(pending, text, state) or await _answer_general(turn, text, trace)
    else:
        tool_name, _ = handler
        run = None
        conditions = conditions_for_tool(state, intent)
        try:
            run, component = await _run_card_tool(
                intent.task, conditions, components, results, trace, supposed
            )
        except JipgeError as error:
            # 조건을 고치면 되는 오류는 안내하고 정상으로 끝낸다. 나머지는 턴 실패다
            trace.fail_tool(error)
            answer = explain_error(error)
            if answer is None:
                raise
            # 받지 못한 조건만 빼고 저장한다. "반영했어요"라고 말하지도 않는다
            intent = drop_conditions(intent, rejected_paths(error))
            state = update_state(saved_state, text, intent)
        if run and run.called:
            if supposed:
                answer = describe_what_if(run.result)
            else:
                birth_year = (conditions.get("person") or {}).get("birthYear")
                answer = describe_result(tool_name, run.result, run.saved_input, birth_year)
            if component and repeats_notice_card(turn.get("recentMessages"), component):
                answer = SAME_NOTICES_TEXT
            pending = None
            if intent.task == TaskName.JUDGE_ELIGIBILITY:
                # 카드는 보냈지만 더 물은 조건이 있다. 그 조건만 답해도 다시 판정한다
                asked = choose_questions(run.result)
                pending = make_pending(intent.task, asked) if asked else None
            if intent.task == TaskName.FIND_NOTICES:
                offered = offer_after_notices(run.result, run.saved_input["district_codes"])
                pending = make_offer(offered) if offered else None
            if outside:
                answer = f"{SEOUL_ONLY_TEXT} {answer}"
        elif run:
            # Tool을 부르지 않았으니 카드도 저장할 결과도 없다(공통 계약 7.4절)
            missing = run.result["missing_fields"]
            answer = ask_missing(missing)
            pending = make_pending(intent.task, [field["path"] for field in missing])
        if wants_region_notices(intent):
            regions = run.result["data"]["regions"] if run and component else None
            notices, offered = await _find_region_notices(
                intent, regions, components, results, trace
            )
            pending = make_offer(offered) if offered else pending
            answer = f"{answer}\n\n{notices}"
    not_done = explain_not_done(intent)
    if not_done:
        answer = f"{answer}\n\n{not_done}"
    unused_rent = explain_unused_rent(text, intent, state)
    if unused_rent:
        answer = f"{answer}\n{unused_rent}"
    answer = add_condition_text(answer, saved_state, text, intent)
    if state.get("pendingQuestion") != pending:
        state = {**state, "pendingQuestion": pending}
    return answer, state


async def _run_card_tool(
    task: TaskName,
    conditions: dict[str, Any],
    components: list[dict[str, Any]],
    results: list[dict[str, Any]],
    trace: TurnTrace,
    supposed: dict[str, Any] | None = None,
) -> tuple[ToolRun, dict[str, Any] | None]:
    """Tool을 실행해 카드를 만들고 (실행 결과, 카드)를 돌려준다.

    조건이 부족하거나 물어본 지역의 공고가 없으면 카드는 None이다.
    카드가 없으면 결과도 저장하지 않는다.
    """
    tool_name, build_card = TASK_HANDLERS[task]
    trace.start_tool(tool_name)
    run = await run_tool(tool_name, conditions, today_kst(), supposed)
    if not run.called:
        trace.finish_tool(run, None)
        return run, None
    if task == TaskName.FIND_NOTICES and not has_asked_notices(
        run.result["data"]["notices"], run.saved_input["district_codes"]
    ):
        trace.finish_tool(run, None)
        return run, None
    card = build_card(run.result)
    component = _card_event(to_what_if_card(card, supposed) if supposed else card)
    trace.finish_tool(run, component["resultId"])
    components.append(component)
    results.append(
        {
            "resultId": component["resultId"],
            "tool": RESULT_TOOL_NAMES[tool_name],
            "input": run.saved_input,
            "output": run.result,
            "isWhatIf": bool(supposed),
        }
    )
    return run, component


async def _find_region_notices(
    intent: Intent,
    regions: list[dict[str, Any]] | None,
    components: list[dict[str, Any]],
    results: list[dict[str, Any]],
    trace: TurnTrace,
) -> tuple[str, TaskName | None]:
    """추천한 동네의 구에서 공고를 찾아 카드를 만들고 (안내 문장, 제안한 작업)을 돌려준다(REQ-028).

    regions가 None이면 추천을 실행하지 못한 것이다. 추천이 없으면 서울 전체로 넓혀 찾지 않는다.
    """
    if regions is None:
        return WAIT_REGION_TEXT, None
    if not regions:
        return NO_REGION_TEXT, None
    codes = choose_districts(intent, regions)
    # 이 공고 검색에만 쓴다. 추천한 구를 사용자가 말한 희망 지역으로 저장하지 않는다
    conditions = {"region": {"sigunguCodes": codes}}
    try:
        run, _ = await _run_card_tool(TaskName.FIND_NOTICES, conditions, components, results, trace)
    # DB 장애처럼 JipgeError가 아닌 오류도 있다. 이미 끝낸 추천은 지켜야 해서 넓게 잡는다(REQ-022)
    except Exception as error:
        trace.fail_tool(error)
        logger.warning("추천 뒤 공고 찾기 실패: %s", type(error).__name__)
        return NOTICES_FAILED_TEXT, None
    found = describe_result("policy_search_notices", run.result, run.saved_input)
    offered = offer_after_notices(run.result, codes)
    # 공고가 없으면 안내 문장에 구 이름이 이미 있다
    return (found if offered else f"{describe_districts(codes)} {found}"), offered


async def _start_risk_analysis(turn: dict[str, Any], components: list[dict[str, Any]]) -> str:
    """위험분석 입력 카드를 만든다. 분석은 사용자가 카드의 버튼으로만 시작한다(REQ-042).

    위험분석은 회원만 쓸 수 있다. 비회원에게는 카드를 보내지 않는다.
    """
    if turn["subject"]["type"] != "MEMBER":
        return RISK_LOGIN_TEXT
    component = _card_event(build_risk_input_card(), has_result=False)
    components.append(component)
    return RISK_INPUT_TEXT


async def _answer_general(turn: dict[str, Any], text: str, trace: TurnTrace) -> str:
    """맡을 작업이 없는 말에 답한다. 일반 주거 질문은 설명하고, 나머지는 맥락에 맞게 안내한다.

    LLM을 쓸 수 없으면 고정 안내 문장을 쓴다(REQ-018).
    """
    llm = get_general_llm()
    question = hide_private(text)
    # 의도 분류부터 LLM이 실패했으면 다시 부르지 않는다. 또 실패하면 그만큼 더 기다린다
    if llm is None or not question or trace.llm_log.fallback_reason:
        return UNSUPPORTED_TEXT
    try:
        return compose_general(await llm(question, turn.get("recentMessages")))
    # 하루 상한, 시간 초과, 검사 실패 모두 고정 안내로 대신할 수 있어 넓게 잡는다
    except Exception as error:
        logger.warning("일반 답변 LLM 실패, 고정 안내 사용: %s", type(error).__name__)
        return UNSUPPORTED_TEXT


async def _answer_risk_report(turn: dict[str, Any], text: str, trace: TurnTrace) -> str:
    """위험분석 보고서 질문에 답한다. 답변에만 쓰므로 카드도 저장할 결과도 없다.

    보고서 조회와 법령 검색을 함께 실행하고, LLM이 설명을 쓴다. 보고서를 받지 못하면 내용을 답하지
    않는다. 법령이나 LLM만 실패하면 보고서로 답한다(contract_get_report 명세 10절).
    """
    if turn["subject"]["type"] != "MEMBER":
        return RISK_LOGIN_TEXT
    report_id = find_report_id(turn["state"])
    if report_id is None:
        return NO_REPORT_TEXT
    llm = get_report_llm()
    question = hide_private(text)
    record = trace.start_tool("contract_get_report")
    # LLM이 없으면 맞는 조항을 고를 수 없어 찾지 않는다
    law_task = asyncio.create_task(_find_laws(question, trace)) if llm and question else None
    try:
        try:
            run = await get_risk_report(
                report_id, choose_sections(text), turn["subject"]["id"], today_kst()
            )
        except JipgeError as error:
            trace.fail_tool(error, record)
            return error.message
        # 새 결과가 아니라 읽은 보고서의 ID다. 실행 기록에는 보고서 ID와 상태만 남긴다(D-23)
        trace.finish_tool(run, report_id, record)
        data = run.result["data"]
        if law_task is None:
            return describe_report(data)
        laws = await law_task
    finally:
        if law_task:
            law_task.cancel()  # 끝난 작업이면 아무 일도 없다
    try:
        result = await llm(question, data, laws)
    # 하루 상한, 시간 초과, 검사 실패 모두 고정 답변으로 대신할 수 있어 넓게 잡는다
    except Exception as error:
        logger.warning("보고서 답변 LLM 실패, 고정 답변 사용: %s", type(error).__name__)
        return describe_report(data)
    notes = {law.number: law.explanation for law in result.laws}  # 같은 조항은 한 번만 쓴다
    return compose_answer(
        data, result.answer, [(laws[number - 1], note) for number, note in notes.items()]
    )


async def _find_laws(question: str, trace: TurnTrace) -> list[dict[str, Any]]:
    """질문과 가까운 법령 조항. 실패하면 기록하고 빈 목록을 준다."""
    record = trace.start_tool("contract_search_law")
    try:
        run = await search_law(question, today_kst())
    except (JipgeError, TimeoutError) as error:
        trace.fail_tool(error, record)
        return []
    trace.finish_tool(run, None, record)
    return run.result["data"]["passages"]


async def _answer_notice_text(
    turn: dict[str, Any], text: str, intent: Intent, trace: TurnTrace
) -> str:
    """공고 내용 질문에 답한다. 답변에만 쓰므로 카드도 저장할 결과도 없다(공통 계약 7.4절).

    찾은 문단을 LLM이 짧게 요약한다. 요약을 쓸 수 없으면 원문의 위치를 안내한다.
    """
    title = None
    if points_to_notice(text):
        titles = shown_titles(last_card(turn.get("recentMessages")))
        if len(titles) != 1:
            return ask_which_notice(titles)
        title = titles[0]
    trace.start_tool("policy_search_notices")
    question = make_question(text, intent, title)
    run = await search_notice_text(question, SEARCH_TOP_K, today_kst())
    trace.finish_tool(run, None)
    passages = choose_passages(run.result, title)
    if not passages:
        return NO_PASSAGE_TEXT
    llm = get_notice_llm()
    if llm is None:
        return point_to_source(passages)
    try:
        result = await llm(question, passages)
    # 하루 상한, 시간 초과, 검사 실패 모두 원문 안내로 대신할 수 있어 넓게 잡는다
    except Exception as error:
        logger.warning("공고 답변 LLM 실패, 원문 안내 사용: %s", type(error).__name__)
        return point_to_source(passages)
    used = [passages[number - 1] for number in dict.fromkeys(result.passages)]
    return compose_notice_answer(add_rank(result), used) if used else NO_PASSAGE_TEXT


async def _report_failure(
    turn: dict[str, Any],
    components: list[dict[str, Any]],
    results: list[dict[str, Any]],
    code: str = "AI_FAILED",
    trace: dict[str, Any] | None = None,
) -> bool:
    """Spring에 턴 실패를 알리고, 저장됐는지 돌려준다. 보고가 실패해도 오류를 올리지 않는다."""
    try:
        await spring.fail_turn(
            turn["turnId"],
            turn["turnToken"],
            {
                "code": code,
                "retryable": True,
                "partialText": None,
                "components": components,
                # 이미 보낸 card의 결과. 없으면 card의 resultId가 null로 저장된다
                "results": results,
                "trace": trace or {},
            },
        )
    except Exception:
        logger.exception("턴 실패 보고 실패")
        return False
    return True


async def _send_cards(key: str, components: list[dict[str, Any]]) -> None:
    for component in components:
        await publish_event(key, "card", component)


async def _run_turn(
    key: str,
    turn: dict[str, Any],
    turn_input: TurnInput,
    received_at: float | None = None,
    first_event_ms: int | None = None,
) -> None:
    """응답 뒤에 실행한다. token 조각들 → card → 완료 보고 → done.

    turn은 Spring 턴 접수 응답이다. done은 완료 보고가 성공한 뒤에 보낸다(저장이 끝나야
    화면이 상세 조회·핀을 켤 수 있다, 인터페이스 명세 4.3). 실패하면 실패 보고 뒤 error를 보낸다.
    received_at(요청을 받은 시각)과 first_event_ms(첫 status까지 걸린 시간)는 처리 시간 기록에 쓴다.
    """
    received_at = received_at or time.monotonic()
    components: list[dict[str, Any]] = []  # 이번 턴에 만든 card. 완료·실패 보고에 넣는다
    # card가 가리키는 Tool 결과. 같은 보고에 넣어야 Spring이 card의 resultId를 연결한다
    # (backend TurnService resolveResultId: 없으면 null로 저장 → 상세 조회·핀 불가)
    results: list[dict[str, Any]] = []
    cards_sent = False
    trace = TurnTrace(state=turn["state"], llm_log=start_llm_log())
    limit = asyncio.timeout(TURN_TIMEOUT_SECONDS)
    try:
        async with limit:
            if isinstance(turn_input, OnboardingInput):
                # 카드 값은 이미 검사했다. 문장이 없으니 LLM도 부르지 않는다
                submitted = turn_input.conditions.to_paths()
                state = apply_start_conditions(turn["state"], submitted)
                answer = describe_start(submitted)
            else:
                answer, state = await _answer_message(
                    turn, turn_input.text, components, results, trace
                )
            pieces = _split_tokens(answer)
            delay = _token_delay(len(pieces))
            for piece in pieces:
                await asyncio.sleep(delay)
                await publish_event(key, "token", {"text": piece})
            # 글을 먼저 읽고 카드를 보게 한다(인터페이스 명세 4.2)
            await _send_cards(key, components)
            cards_sent = True

        trace.stage = "SAVE"
        # 완료 보고는 제한에 넣지 않는다. 보고 도중에 끊으면 저장됐는데도 화면에 오류가 보일 수 있다
        report = {
            "assistantMessage": answer,
            "components": components,
            "results": results,
            "supersedes": [],
            "baseStateVersion": turn["stateVersion"],
            "state": state,
            "trace": trace.build(state_after=state),
            "timings": {
                "firstEventMs": first_event_ms,
                # 저장하기 직전까지다. 저장이 끝난 시각은 이 보고에 담을 수 없다
                "totalMs": round((time.monotonic() - received_at) * 1000),
            },
        }
        completed = await spring.complete_turn(turn["turnId"], turn["turnToken"], report)
        await publish_event(
            key,
            "done",
            {
                "assistantMessageId": completed["assistantMessageId"],
                "stateVersion": completed["stateVersion"],
            },
        )
    except Exception as exc:
        code, detail = AI_FAILED_ERROR
        if limit.expired():
            code, detail = TIMEOUT_ERROR
        elif isinstance(exc, LLMCallBlockedError):
            code, detail = UNAVAILABLE_ERROR
        # 사용자 문장 원문은 로그에 남기지 않는다(common.md 6절)
        logger.exception("턴 실행 실패 code=%s", code)
        # 실패 보고가 실패해도 error 이벤트는 보낸다. 안 보내면 화면이 끝을 영영 못 받는다
        saved = await _report_failure(turn, components, results, code, trace.build(error=exc))
        if not cards_sent:
            # 이미 끝낸 결과는 보여 준다. 보내다 멈췄어도 처음부터 다시 보낸다.
            # 같은 componentId는 화면이 한 번만 그린다
            try:
                await _send_cards(key, components)
            except Exception:
                logger.exception("실패한 턴의 카드 전송 실패")
        await publish_event(
            key,
            "error",
            {
                "code": code,
                "detail": detail,
                "retryable": True,
                # 카드를 보냈는지가 아니라 저장됐는지다(인터페이스 명세 4.3)
                "partial": saved and bool(components),
            },
        )


@router.post(
    "/conversations/{conversation_id}/turns",
    status_code=202,
    response_model=CreateTurnResponse,
)
async def create_turn(
    conversation_id: str,
    body: CreateTurnRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> CreateTurnResponse:
    """턴을 접수한다. Spring 턴 접수 → 첫 status → 202.

    나머지 이벤트(token 조각들 → card → done)는 응답 뒤에 _run_turn이 넣는다.
    status를 202 전에 넣어야 GET이 키 없음(404)을 받지 않는다. 첫 status 3초 이내(명세 4.2).
    """
    received_at = time.monotonic()
    # 회원인지 비회원인지는 Spring이 정한다. 쿠키가 둘 다 없으면 401이 그대로 화면에 간다
    # jwt·비회원 ID·IP는 로그에 남기지 않는다(common.md 6절)
    jwt, guest_id = user_cookies(request)
    # turnId는 Spring이 만든다(테이블 정의서 128행). input은 camelCase dict로 보낸다
    # 보내지 않은 항목은 뺀다. null(지움)과 구분하기 위해서다
    input_ = body.input.model_dump(by_alias=True, exclude_unset=True)
    turn = await spring.accept_turn(
        conversation_id,
        body.client_message_id,
        input_,
        jwt,
        guest_id=guest_id,
        client_ip=client_ip(request),
    )
    turn_id = turn["turnId"]
    key = TURN_EVENTS_KEY.format(turn_id=turn_id)
    response = CreateTurnResponse(turn_id=turn_id, events_url=f"/ai/v1/turns/{turn_id}/events")

    # 같은 clientMessageId의 재전송이면 AI를 다시 실행하지 않는다(NFR-029). Spring은 재전송을
    # 질문 횟수에 세지 않으므로, 실행하면 한도 없이 LLM을 부를 수 있다
    # replayed가 없으면(backend#65 배포 전) 새 턴으로 본다
    if turn.get("replayed", False):
        if await wait_for_events(key):
            return response
        # 첫 요청이 이벤트를 만들기 전에 끊겼거나, 보관 시간(10분)이 지났다. 202를 주면 화면이
        # 404만 받는다. 실행 중으로 남은 턴을 끝내 새 질문을 받게 한다(끝난 턴이면 Spring이 무시)
        await _report_failure(turn, [], [])
        raise UpstreamUnavailableError()

    first_status = {"phase": "STARTED", "message": "답변을 준비하고 있어요"}
    try:
        await start_events(key, owner_of(turn["subject"]), first_status)
    except Exception:
        # 턴을 끝내지 않으면 실행 중으로 남아, 같은 대화의 새 질문이 한동안 409로 막힌다
        await _report_failure(turn, [], [])
        raise
    first_event_ms = round((time.monotonic() - received_at) * 1000)
    background_tasks.add_task(_run_turn, key, turn, body.input, received_at, first_event_ms)
    return response


async def require_turn_access(turn_id: str, request: Request) -> str:
    """본인 턴인지 확인하고 이벤트 키를 돌려준다. 쿠키 없음 401, 없음 404, 남의 턴 403.

    SSE 응답이 시작된 뒤에는 상태 코드를 바꿀 수 없다.
    그래서 엔드포인트보다 먼저 도는 의존성(Depends)에서 확인한다.
    """
    key = TURN_EVENTS_KEY.format(turn_id=turn_id)
    await require_event_owner(request, key, "턴을 찾을 수 없습니다")
    return key


@router.get("/turns/{turn_id}/events", response_class=EventSourceResponse)
async def stream_turn_events(
    key: str = Depends(require_turn_access),
    last_event_id: str | None = Header(default=None),
) -> AsyncIterator[ServerSentEvent]:
    """Stream의 이벤트를 SSE로 보낸다. 재연결이면 Last-Event-ID 다음 이벤트부터 보낸다."""
    async for event in read_events(key, last_event_id):
        yield event
