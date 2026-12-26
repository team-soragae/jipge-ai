"""Spring 내부 API 클라이언트. (Part: 에이전트 / 담당: 소민)

FastAPI는 무상태다. 매 턴 Spring 턴 접수로 맥락(state 등)을 받고, 완료 보고로 결과를 돌려준다.
기준: API 명세 v2.0 「Spring 내부 API」, backend InternalTurnController.
M1은 사용자 JWT만 Bearer로 보낸다. 서비스 토큰·턴 토큰은 backend #10에서 붙인다.
"""

from functools import lru_cache
from typing import Any

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import ExternalAPIError, JipgeError


class SpringSettings(BaseSettings):
    """Spring 연결 설정. 환경 변수 접두사 SPRING_."""

    model_config = SettingsConfigDict(env_prefix="SPRING_", env_file=".env", extra="ignore")

    base_url: str = "http://localhost:8080"
    # 로컬 HTTP는 session, 운영 HTTPS는 __Host-session (backend AuthCookies.java)
    session_cookie_name: str = "session"
    # 첫 status를 3초 안에 보내야 한다(인터페이스 명세 4.2). 길게 잡지 않는다
    timeout_seconds: float = 5.0

    # JWT 설정값
    jwt_issuer: str = "jipge-backend"
    jwt_audience: str = "jipge"
    jwks_timeout_seconds: float = 2.0
    jwks_cache_seconds: int = 600


@lru_cache
def get_spring_settings() -> SpringSettings:
    return SpringSettings()


class SpringError(JipgeError):
    """Spring이 돌려준 오류. status·code를 그대로 들고 있어 화면에 같은 코드로 넘어간다."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code  # 클래스 값(500)을 이 객체만의 값으로 덮는다
        self.code = code
        super().__init__(message)


async def _post(path: str, payload: dict[str, Any], jwt: str | None = None) -> dict[str, Any]:
    """Spring 내부 API에 POST한다. 로그에 payload·응답 본문·jwt를 남기지 않는다(common.md 6절)."""
    settings = get_spring_settings()
    headers = {"Authorization": f"Bearer {jwt}"} if jwt else {}
    # TODO: 호출마다 클라이언트를 만들지 않고 get_valkey처럼 하나를 재사용한다
    async with httpx.AsyncClient(
        base_url=settings.base_url, timeout=settings.timeout_seconds
    ) as client:
        try:
            response = await client.post(path, json=payload, headers=headers)
        except httpx.HTTPError as exc:  # 연결 거부, 시간 초과 = Spring이 대답을 못 함
            raise ExternalAPIError("Spring 호출에 실패했습니다") from exc

    if response.is_error:
        try:
            body = response.json()
        except ValueError as exc:  # JSON이 아닌 오류 본문 (프록시 502 HTML 등)
            raise ExternalAPIError("Spring 호출에 실패했습니다") from exc
        code = body.get("code", "SPRING_ERROR")
        detail = body.get("detail", "요청을 처리하지 못했습니다")
        raise SpringError(response.status_code, code, detail)
    # 실패 보고는 200에 본문이 없다(void)
    return response.json() if response.content else {}


async def accept_turn(
    conversation_id: str, client_message_id: str, input_: dict[str, Any], jwt: str | None
) -> dict[str, Any]:
    """POST /internal/v1/conversations/{id}/turns → 201.

    응답 키: turnId, userMessageId, turnToken, subject, profile, stateVersion, state,
    recentMessages.
    subject = {"type": "MEMBER" 또는 "GUEST", "id": 문자열}.
    401·403·404·409·422는 SpringError로 올라가 같은 코드로 화면에 간다.
    """
    path = f"/internal/v1/conversations/{conversation_id}/turns"
    payload = {"clientMessageId": client_message_id, "input": input_}
    return await _post(path, payload, jwt)


async def complete_turn(turn_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """POST /internal/v1/turns/{turnId}/complete → 200 {assistantMessageId, stateVersion}."""
    # TODO(M2): 409 STATE_VERSION_CONFLICT 처리. M1은 state를 바꾸지 않는다
    return await _post(f"/internal/v1/turns/{turn_id}/complete", report)


async def fail_turn(turn_id: str, report: dict[str, Any]) -> None:
    """POST /internal/v1/turns/{turnId}/fail → 200 (본문 없음)."""
    await _post(f"/internal/v1/turns/{turn_id}/fail", report)


async def complete_run(report: dict[str, Any]) -> dict[str, Any]:
    """POST /internal/v1/runs/complete → 201 {resultIds}.

    report 키: subject, results, riskAnalysis?, conversationId?, components?
    - subject = {"type": "MEMBER", "id": 회원 ID 문자열}. GUEST는 backend #12 전까지 422다.
    - Spring은 M1에서 subject를 그대로 믿는다(실행 토큰 검사는 backend #10).
    - components는 Spring이 저장하지 않는다(backend RunService 주석). 탭 실행은 안 보내도 된다.
    """
    # TODO: 명세의 5초·3번 재시도. 외부 API 공통 클라이언트 작업 때 complete_turn과 같이 정한다
    return await _post("/internal/v1/runs/complete", report)
