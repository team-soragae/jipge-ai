"""위험분석 회원 확인. (담당: 화영)

위험분석은 회원 전용이다(설계서 2절). 쿠키의 세션 JWT로 subject를 만든다. 없거나 무효면 401.
JWT 확인(JWKS 서명 검증)은 공통 함수(app.api.runs.subject_from_jwt, 소민)에 맡긴다.
"""

from fastapi import Request

from app.api.runs import subject_from_jwt
from app.clients import spring


async def require_member(request: Request) -> dict[str, str]:
    """회원 subject({type, id})를 돌려준다. 로그인하지 않았거나 세션이 무효면 401."""
    # HTTP 요청에 포함된 쿠키에서 JWT 토큰 가져오기
    token = request.cookies.get(spring.get_spring_settings().session_cookie_name)
    # JWT에서 회원 정보 추출
    return await subject_from_jwt(token)
