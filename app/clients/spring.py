"""Spring 내부 API 클라이언트. (Part: 에이전트 / 담당: 소민)

FastAPI는 무상태다. 매 턴 Spring 턴 접수로 맥락(state 등)을 받고, 완료 보고로 결과를 돌려준다.
기준: API 명세 v2.1 「Spring 내부 API」, backend InternalTurnController·InternalRunController.

요청마다 보내는 인증 헤더 (backend가 local 프로필이 아니면 검사하고, 틀리면 403)
    턴 접수         X-Service-Token(API 토큰) + Authorization(사용자 JWT)
    턴 완료·실패    X-Service-Token(worker 토큰) + X-Turn-Token(접수 응답의 turnToken)
    실행 접수       X-Service-Token(API 토큰) + Authorization(사용자 JWT)
    비회원의 접수   Authorization 대신 X-Guest-Id(비회원 쿠키 값) + X-Client-IP(턴 접수만)
    실행 완료       X-Service-Token(worker 토큰) + X-Run-Token(접수 응답의 runToken)
"""

from functools import lru_cache
from typing import Any

import httpx
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import ExternalAPIError, JipgeError


class SpringSettings(BaseSettings):
    """Spring 연결 설정. 환경 변수 접두사 SPRING_."""

    model_config = SettingsConfigDict(env_prefix="SPRING_", env_file=".env", extra="ignore")

    base_url: str = "http://localhost:8080"
    # 로컬 HTTP는 session, 운영 HTTPS는 __Host-session (backend AuthCookies.java)
    session_cookie_name: str = "session"

    @property
    def guest_cookie_name(self) -> str:
        """비회원 쿠키 이름. 운영이면 세션 쿠키처럼 __Host-가 붙는다(backend AuthCookies.java)."""
        return "__Host-guest" if self.session_cookie_name.startswith("__Host-") else "guest"

    # 첫 status를 3초 안에 보내야 한다(인터페이스 명세 4.2). 길게 잡지 않는다
    timeout_seconds: float = 5.0

    # JWT 설정값
    jwt_issuer: str = "jipge-backend"
    jwt_audience: str = "jipge"
    jwks_timeout_seconds: float = 2.0
    jwks_cache_seconds: int = 600

    # 내부 API 서비스 토큰. backend와 같은 이름·같은 값. 로컬은 비워 둔다
    # 접두사 SPRING_을 붙이지 않으려고 validation_alias로 이름을 직접 정한다
    api_token: SecretStr | None = Field(default=None, validation_alias="INTERNAL_AI_API_TOKEN")
    worker_token: SecretStr | None = Field(
        default=None, validation_alias="INTERNAL_AI_WORKER_TOKEN"
    )


@lru_cache
def get_spring_settings() -> SpringSettings:
    return SpringSettings()


class SpringError(JipgeError):
    """Spring이 돌려준 오류. status·code를 그대로 들고 있어 화면에 같은 코드로 넘어간다.

    retry_after는 Spring의 Retry-After 헤더다. 429에 있으면 화면에도 보낸다(API 명세 오류 표).
    """

    def __init__(
        self, status_code: int, code: str, message: str, retry_after: str | None = None
    ) -> None:
        self.status_code = status_code  # 클래스 값(500)을 이 객체만의 값으로 덮는다
        self.code = code
        super().__init__(message)
        if retry_after:
            self.headers["Retry-After"] = retry_after


async def _post(
    path: str,
    payload: dict[str, Any] | None,
    service_token: SecretStr | None,
    jwt: str | None = None,
    turn_token: str | None = None,
    run_token: str | None = None,
    guest_id: str | None = None,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """Spring 내부 API에 POST한다. 로그에 payload·응답 본문·jwt·토큰을 남기지 않는다.

    비회원 ID와 IP도 남기지 않는다. ID를 아는 사람은 그 비회원으로 처리된다.
    jwt가 있으면 항상 회원이다. guest_id와 client_ip를 보내지 않는다.

    토큰이 비어 있으면(로컬) 그 헤더를 보내지 않는다. payload가 None이면 본문 없이 보낸다.
    """
    settings = get_spring_settings()
    headers = {}

    if jwt:
        headers["Authorization"] = f"Bearer {jwt}"
    elif guest_id:
        headers["X-Guest-Id"] = guest_id
        if client_ip:
            headers["X-Client-IP"] = client_ip
    if service_token:
        headers["X-Service-Token"] = service_token.get_secret_value()
    if turn_token:
        headers["X-Turn-Token"] = turn_token
    if run_token:
        headers["X-Run-Token"] = run_token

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
        raise SpringError(response.status_code, code, detail, response.headers.get("Retry-After"))
    # 실패 보고는 200에 본문이 없다(void)
    return response.json() if response.content else {}


async def accept_turn(
    conversation_id: str,
    client_message_id: str,
    input_: dict[str, Any],
    jwt: str | None,
    guest_id: str | None = None,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """POST /internal/v1/conversations/{id}/turns → 201.

    응답 키: turnId, userMessageId, turnToken, subject, profile, stateVersion, state,
    recentMessages, replayed.
    replayed는 같은 clientMessageId로 이미 접수한 턴이면 true다(backend#65).
    subject = {"type": "MEMBER" 또는 "GUEST", "id": 문자열}.
    client_ip는 비회원에게 필수다. Spring이 IP마다 하루 질문 수를 센다.
    401·403·404·409·410(비회원 만료)·422·429(질문 수 초과)는 SpringError로 올라가
    같은 코드로 화면에 간다.
    """
    path = f"/internal/v1/conversations/{conversation_id}/turns"
    payload = {"clientMessageId": client_message_id, "input": input_}
    return await _post(
        path,
        payload,
        get_spring_settings().api_token,
        jwt=jwt,
        guest_id=guest_id,
        client_ip=client_ip,
    )


async def complete_turn(turn_id: str, turn_token: str, report: dict[str, Any]) -> dict[str, Any]:
    """POST /internal/v1/turns/{turnId}/complete → 200 {assistantMessageId, stateVersion}.

    turn_token은 턴 접수 응답의 turnToken을 그대로 돌려준다.
    """
    # TODO(M2): 409 STATE_VERSION_CONFLICT 처리. 지금은 다른 오류처럼 턴 실패로 끝난다
    return await _post(
        f"/internal/v1/turns/{turn_id}/complete",
        report,
        get_spring_settings().worker_token,
        turn_token=turn_token,
    )


async def fail_turn(turn_id: str, turn_token: str, report: dict[str, Any]) -> None:
    """POST /internal/v1/turns/{turnId}/fail → 200 (본문 없음). turn_token은 위와 같다."""
    await _post(
        f"/internal/v1/turns/{turn_id}/fail",
        report,
        get_spring_settings().worker_token,
        turn_token=turn_token,
    )


async def accept_run(jwt: str | None, guest_id: str | None = None) -> dict[str, Any]:
    """POST /internal/v1/runs → 201 {runToken, subject}. 탭 실행·위험분석을 시작할 때 부른다.

    Spring은 사용자를 확인하고 토큰만 발급한다. 저장하는 것은 없다.
    runToken과 subject는 complete_run에 그대로 돌려준다. 둘의 사용자가 다르면 Spring이 403을 준다.
    401·403(약관 동의 전 등)·410(비회원 만료)은 SpringError로 올라가 같은 코드로 화면에 간다.
    """
    return await _post(
        "/internal/v1/runs", None, get_spring_settings().api_token, jwt=jwt, guest_id=guest_id
    )


async def complete_run(report: dict[str, Any], run_token: str | None = None) -> dict[str, Any]:
    """POST /internal/v1/runs/complete → 201 {resultIds}.

    report 키: subject, results, riskAnalysis?, conversationId?, components?
    - subject: accept_run 응답의 값. {"type": "MEMBER" 또는 "GUEST", "id": 문자열}.
      비회원의 위험분석 결과는 Spring이 422를 준다(회원 전용).
    - components는 Spring이 저장하지 않는다(backend RunService 주석). 탭 실행은 안 보내도 된다.
    """
    # TODO(#63): 등기부 분석(contract/document/service.py)은 아직 run_token을 넘기지 않는다.
    #   없으면 local이 아닌 backend가 403을 준다. 그쪽도 넘기면 필수 인자로 바꾼다
    # TODO: 명세의 5초·3번 재시도. 외부 API 공통 클라이언트 작업 때 complete_turn과 같이 정한다
    return await _post(
        "/internal/v1/runs/complete",
        report,
        get_spring_settings().worker_token,
        run_token=run_token,
    )
