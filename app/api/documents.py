"""등기부 분석 진행 API (M1 목업). (Part: 에이전트 / 담당: 소민)

M1 범위는 "분석 진행" 버튼 하나다: POST /documents/{documentId}/analyze → 202 {runId}.
실행 이벤트는 탭 실행과 같은 GET /runs/{runId}/events로 받는다(status → done {resultId}).
근거: API 명세 v2.0 137·140행, OCR·위험분석 설계서 9.4절.

업로드·추출값 조회·수정·취소(POST·GET·PUT·DELETE /documents)는 화영 담당이다(WBS 160·162행).
화영이 실제 문서 API를 만들면 이 파일의 목업 부분(문서 확인, 결과 읽기)을 그쪽 것으로 바꾼다.
"""

import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from ulid import ULID

from app.api.agent import CamelModel
from app.api.runs import publish_run_error, start_run, subject_from_jwt
from app.api.streams import publish_event
from app.clients import spring
from app.domains.contract.mocks import load_registry_extract
from app.tools.mock_results import load_mock_result

router = APIRouter(tags=["documents"])

logger = logging.getLogger(__name__)


class AnalyzeRequest(CamelModel):
    """분석 진행 요청. JSON은 conversationId?·salePriceOverride? (둘 다 안 보내도 된다)."""

    conversation_id: str | None = None  # 대화에서 눌렀으면 그 대화. 결과 카드를 붙일 곳
    sale_price_override: int | None = None  # 시세가 없을 때 사용자가 넣은 매매가(원). 설계서 6절


class AnalyzeResponse(CamelModel):
    """202 응답. JSON은 runId 하나. 탭 실행과 달리 eventsUrl이 없다(API 명세 137행).

    화면은 /ai/v1/runs/{runId}/events를 연다.
    """

    run_id: str


async def _run_analyze(
    key: str, document_id: str, body: AnalyzeRequest, subject: dict[str, str]
) -> None:
    """응답 뒤에 실행한다. 목업 보고서 → Spring 저장(runs/complete + riskAnalysis) → done.

    runs.py _run_tool과 같은 흐름이다. 다른 점은 이력 목록용 riskAnalysis를 같이 보내는 것.
    """
    try:
        # M1 목업 두 개 (모두 합성 데이터)
        # [확인] 화영의 analyze_risk ToolResult 형식이 아직 없다.
        #   M1은 카드 목업의 props를 output으로 쓴다
        report_output = load_mock_result("contract_risk_report_card")["props"]
        # 사용자가 확인한 추출값. 실제로는 PUT /documents/{id}/fields로 고친 값이다(화영 #94 목업)
        confirmed = load_registry_extract()["extracted"]

        result_id = f"res_{ULID()}"
        report = {
            "subject": subject,
            "conversationId": body.conversation_id,
            "results": [
                {
                    "resultId": result_id,
                    "tool": "analyze_risk",  # 공통 Tool 계약 7.3절 저장 이름
                    # analysis_results.input = 계산 입력 전체 (backend ResultPayload 주석)
                    "input": {
                        "documentId": document_id,
                        "confirmedData": confirmed,
                        "salePriceOverride": body.sale_price_override,
                    },
                    "output": report_output,
                }
            ],
            "riskAnalysis": _risk_analysis(result_id, report_output, confirmed),
            # components(카드)는 보내지 않는다. Spring이 M1에서 저장하지 않는다(RunService 주석)
            # [확인] 설계서 9.4절은 components[]로 보내자고 제안했다.
            #   대화에서 누른 경우 카드를 어디 붙일지는 명세에 없다
        }
        completed = await spring.complete_run(report)
        await publish_event(key, "done", {"resultId": completed["resultIds"][0]})
    except Exception as exc:
        # 주소·소유자 등 추출값은 로그에 남기지 않는다(설계서 11.1, NFR-017)
        logger.exception("등기부 분석 실패 documentId=%s", document_id)
        await publish_run_error(key, exc)
    # TODO: 분석이 끝나면(성공·실패 모두) 원본·추출값을 지운다(설계서 2절 B7).
    #   문서 저장소(화영)가 생기면 붙인다


def _risk_analysis(
    result_id: str, output: dict[str, Any], confirmed: dict[str, Any]
) -> dict[str, Any]:
    """이력 목록용 요약(risk_analyses 한 행). 형식은 backend RunCompleteRequest.RiskAnalysisPayload.

    보고서 이름과 Spring 이름이 다르다: depositKrw → deposit, counts.* → *Count.
    """
    counts = output["counts"]
    return {
        "resultId": result_id,  # results[]의 resultId와 같아야 한다. 다르면 Spring이 422
        "addressMasked": output["addressMasked"],
        "deposit": output["depositKrw"],
        "issuedDate": output["issuedDate"],
        "overallLevel": output["overallLevel"],  # NO_SIGNAL·CHECK_NEEDED·SIGNAL (backend RiskLevel)
        "signalCount": counts["signal"],
        "checkCount": counts["checkNeeded"],
        "unknownCount": counts["unknown"],
        "confirmedData": confirmed,
    }


@router.post(
    "/documents/{document_id}/analyze",
    status_code=202,
    response_model=AnalyzeResponse,
)
async def analyze_document(
    document_id: str,
    body: AnalyzeRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> AnalyzeResponse:
    """ "분석 진행" 버튼. 실행을 시작하고 runId를 돌려준다. 회원만 쓴다(설계서 2절)."""
    # TODO(M1 목업): 아래는 문서 저장소(화영)가 생기면 붙인다
    #   - documentId가 있는지, 본인 것인지 확인 (지금은 아무 id나 받는다)
    #   - 필수 항목(발급일·주소·소유자) 검사 → 422 REQUIRED_FIELDS_MISSING (명세 137행, REQ-042)
    jwt = request.cookies.get(spring.get_spring_settings().session_cookie_name)
    subject = subject_from_jwt(jwt)  # Stream보다 먼저. 401이면 run:* 키가 생기지 않는다

    run_id, key = await start_run("등기부를 분석하고 있어요")
    background_tasks.add_task(_run_analyze, key, document_id, body, subject)

    return AnalyzeResponse(run_id=run_id)
