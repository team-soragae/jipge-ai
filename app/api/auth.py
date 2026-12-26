"""세션 JWT 검증과 인증 오류. (Part: 에이전트 / 담당: 소민)

Spring이 발급한 세션 JWT를 JWKS 공개키로 검증한다(API 명세 v2.1 28행, D-08).
기준: backend SessionTokenService (typ·iss·aud·exp, 기기 세션 sid).
"""

from typing import Any

import jwt
from fastapi import status
from redis.exceptions import RedisError

from app.clients import jwks, spring
from app.clients.jwks import UpstreamUnavailableError
from app.clients.valkey import get_valkey
from app.core.exceptions import JipgeError

# backend SessionTokenService와 같은 값. 바꾸면 backend와 같이 바꾼다 (설정이 아니라 상수)
TOKEN_TYPE = "session+jwt"
ALGORITHMS = ["RS256"]  # 헤더의 alg를 믿지 않고 서버가 정한다
REQUIRED_CLAIMS = ["exp", "iat", "sub", "sid", "jti"]  # API 명세 v2.1 28행
SESSION_KEY_PREFIX = "auth:session:"  # backend ValkeyDeviceSessionStore.KEY_PREFIX


class LoginRequiredError(JipgeError):
    """로그인 쿠키가 없거나 읽을 수 없다. 문구는 API 명세 v2.1 238행."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "LOGIN_REQUIRED"
    message = "로그인 후 이용할 수 있습니다."


class SessionExpiredError(JipgeError):
    """세션 JWT가 만료·무효다. 문구는 API 명세 v2.1 237행.

    서명, exp, iss·aud·typ, 필수 클레임, 모르는 kid, 형식 오류, 세션 없음(로그아웃)이
    모두 여기에 해당한다.
    """

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "SESSION_EXPIRED"
    message = "로그인 후 이용할 수 있습니다."


async def verify_session_jwt(token: str) -> dict[str, Any]:
    """세션 JWT를 JWKS로 검증하고 클레임을 돌려준다.

    검증 실패와 세션 없음(Valkey에 auth:session:{sid}가 없음)은 SessionExpiredError(401),
    JWKS를 못 받거나 Valkey에 접속하지 못하면 UpstreamUnavailableError(503).
    토큰 값은 로그에 남기지 않는다(common.md 6절).
    """
    settings = spring.get_spring_settings()

    # 1. kid 꺼내기. 서명 확인 전 값이라 키를 고르는 데만 쓴다
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.InvalidTokenError as exc:  # 형식 아님 (노트북: "abc" → DecodeError)
        raise SessionExpiredError() from exc
    if not kid:
        raise SessionExpiredError()

    # 2. 공개키 고르기. UpstreamUnavailableError(503)는 잡지 않고 그대로 올린다
    signing_key = await jwks.get_signing_key(kid)
    if signing_key is None:  # 모르는 kid (한 번 다시 받아 봤는데도 없음)
        raise SessionExpiredError()

    # 3. 서명·exp·iss·aud·필수 클레임 (노트북 5절 VERIFY와 같은 값, 이번엔 설정에서)
    try:
        decoded = jwt.decode_complete(
            token,
            signing_key.key,
            algorithms=ALGORITHMS,
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.InvalidTokenError as exc:
        raise SessionExpiredError() from exc

    # 4. typ. decode_complete가 확인하지 않는다(노트북 6절). 서명이 통과한 헤더로 본다
    if decoded["header"].get("typ") != TOKEN_TYPE:
        raise SessionExpiredError()

    # 5. 기기 세션 확인. 로그아웃하면 Spring이 키를 지운다(테이블 정의서 v2.1 549행)
    #    require는 키가 있는지만 보므로 null·빈 문자열은 여기서 거른다
    sid = decoded["payload"]["sid"]
    if not isinstance(sid, str) or not sid:
        raise SessionExpiredError()

    valkey = get_valkey()
    try:
        exists = await valkey.exists(SESSION_KEY_PREFIX + sid)  # 있는 키 개수 (0 또는 1)
    except RedisError as exc:  # 사용자 토큰 문제가 아니라 503 (2번 JWKS와 같은 처리)
        raise UpstreamUnavailableError() from exc
    if not exists:
        raise SessionExpiredError()

    return decoded["payload"]
