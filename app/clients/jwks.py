"""Spring JWKS 클라이언트. (Part: 에이전트 / 담당: 소민)

세션 JWT 서명을 확인할 공개키 목록(JWK Set)을 Spring `GET /internal/v1/jwks`에서 받아 캐시한다.
기준: API 명세 v2.1 151행(2초, 10분 캐시, 모르는 kid면 한 번 다시 조회), backend JwksController.
"""

import time

import httpx
import jwt
from fastapi import status

from app.clients import spring
from app.core.exceptions import JipgeError

JWKS_PATH = "/internal/v1/jwks"


class UpstreamUnavailableError(JipgeError):
    """JWKS를 받지 못했다(연결 실패, 2초 초과, 오류 응답, 형식 오류). 문구는 API 명세 v2.1 262행.

    세션 확인(auth.py 5번)에서 Valkey에 접속하지 못할 때도 같은 이유로 이 오류를 쓴다.

    사용자 토큰 문제가 아니므로 401로 바꾸지 않는다.
    화면이 로그인 만료로 처리하지 않게 503으로 둔다.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "UPSTREAM_UNAVAILABLE"
    message = "지금은 이 정보를 가져올 수 없어요. 잠시 후 다시 시도해주세요."


async def _fetch_jwks() -> jwt.PyJWKSet:
    """Spring에서 JWK Set을 받는다. 실패하면 모두 UpstreamUnavailableError."""
    settings = spring.get_spring_settings()

    # TODO: 호출마다 클라이언트를 만들지 않고 하나를 재사용한다 (spring._post와 같은 TODO)
    async with httpx.AsyncClient(
        base_url=settings.base_url, timeout=settings.jwks_timeout_seconds
    ) as client:
        try:
            response = await client.get(JWKS_PATH)
        except httpx.HTTPError as exc:  # 연결 거부, 2초 초과 = Spring이 대답을 못 함
            raise UpstreamUnavailableError() from exc

    if response.is_error:  # 404·500도 "못 받음". 원인 예외가 없어서 from이 없다
        raise UpstreamUnavailableError()

    try:
        # Spring 응답이 {"keys": [...]} 모양 그대로라 받은 JSON을 바로 넣는다
        return jwt.PyJWKSet.from_dict(response.json())
    # JSON 아님(ValueError), 키 없음·형식 틀림(PyJWKSetError)
    except (ValueError, jwt.PyJWKSetError) as exc:
        raise UpstreamUnavailableError() from exc


# 마지막으로 받은 JWK Set과 받은 시각. 프로세스 하나가 같이 쓴다
_jwk_set: jwt.PyJWKSet | None = None
_fetched_at: float = 0.0  # time.monotonic() 값


async def _refresh() -> jwt.PyJWKSet:
    """JWKS를 새로 받아 캐시에 넣는다. 실패하면 UpstreamUnavailableError가 그대로 올라간다."""
    global _jwk_set, _fetched_at  # 모듈 변수에 새 값을 넣으려면 필요하다
    _jwk_set = await _fetch_jwks()
    _fetched_at = time.monotonic()  # 시계 시각이 아니라 앞으로만 가는 초시계. 차이만 쓴다
    return _jwk_set


def _is_fresh() -> bool:
    """캐시가 있고 jwks_cache_seconds가 안 지났으면 True."""
    if _jwk_set is None:
        return False
    max_age = spring.get_spring_settings().jwks_cache_seconds
    return (time.monotonic() - _fetched_at) < max_age


def _find(jwk_set: jwt.PyJWKSet, kid: str) -> jwt.PyJWK | None:
    """kid에 맞는 키. 없으면 None (jwk_set[kid]는 KeyError를 낸다. 노트북 6절)."""
    try:
        return jwk_set[kid]
    except KeyError:
        return None


async def get_signing_key(kid: str) -> jwt.PyJWK | None:
    """kid에 맞는 공개키. 모르는 kid면 JWKS를 한 번만 다시 받아 보고, 그래도 없으면 None.

    JWKS를 못 받으면 UpstreamUnavailableError(503)가 그대로 올라간다.
    """
    refreshed = False
    if _is_fresh() and _jwk_set is not None:  # 두 번째 조건은 타입 확인용(_is_fresh가 이미 확인)
        jwk_set = _jwk_set
    else:
        jwk_set = await _refresh()
        refreshed = True

    key = _find(jwk_set, kid)
    # 모르는 kid: Spring이 키를 바꿨을 수 있다. 이번 호출에서 아직 안 받았을 때만 한 번 더 받는다
    if key is None and not refreshed:
        jwk_set = await _refresh()
        key = _find(jwk_set, kid)
    return key


def clear_jwks_cache() -> None:
    """캐시를 비운다. 테스트마다 앞 테스트의 키가 남지 않게 fixture에서 부른다."""
    global _jwk_set, _fetched_at
    _jwk_set = None
    _fetched_at = 0.0
