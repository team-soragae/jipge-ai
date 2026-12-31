"""세션 JWT 검증 테스트 (Refs #19).

기준: API 명세 v2.1 28행(검증 항목), 151행(JWKS 캐시·kid 재조회),
테이블 정의서 v2.1 549행(기기 세션 auth:session:{sid}).
"""

from datetime import UTC, datetime, timedelta

import jwt  # PyJWT. 패키지 이름은 pyjwt, import 이름은 jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from app.api import auth
from app.api.auth import LoginRequiredError, SessionExpiredError, verify_session_jwt
from app.clients import jwks
from app.clients.jwks import UpstreamUnavailableError
from app.domains.contract.member import require_member

# 명세 값 (API 명세 v2.1 28행). 앱에서는 SpringSettings에서 읽는다
ISSUER = "jipge-backend"
AUDIENCE = "jipge"
TOKEN_TYPE = "session+jwt"
KID = "test-kid"  # backend는 공개키 지문을 쓴다. 테스트에서는 아무 문자열


# ----------------------------------------------------------------------------
# 1. fixture: 키, 토큰, JWKS 캐시
# ----------------------------------------------------------------------------
@pytest.fixture(scope="module")
def keys():
    """정상 키와 위조용 키. 2048비트 생성이 느려서 파일에서 한 번만 만든다."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, other_key


@pytest.fixture
def make_token(keys):  # ① 다른 fixture(keys)를 인자로 받는다
    """기본은 정상 토큰. 바꿀 클레임·헤더·키만 넘긴다. 값이 None인 클레임은 뺀다."""
    private_key, _ = keys

    # ② 안쪽 함수: 바깥의 private_key를 그냥 쓸 수 있다
    def _make(*, key=None, headers=None, **overrides) -> str:
        now = datetime.now(UTC)  # 부를 때마다 현재 시각
        claims = {
            "sub": "1",  # 회원 ID
            "sid": "s_test",  # 기기 세션 ID. fake_valkey에 있는 세션
            "jti": "j_test",
            "role": "USER",
            "status": "ACTIVE",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + timedelta(minutes=30),  # backend 세션 TTL 30분
        }
        claims.update(overrides)  # 넘긴 것만 덮어쓴다 (예: iss="other")
        # 값이 None인 클레임은 뺀다 (예: sid=None → sid 없는 토큰)
        claims = {name: value for name, value in claims.items() if value is not None}

        token_headers = {"kid": KID, "typ": TOKEN_TYPE}
        token_headers.update(headers or {})  # 예: headers={"kid": "unknown"}

        return jwt.encode(claims, key or private_key, algorithm="RS256", headers=token_headers)

    return _make  # ③ 호출 결과가 아니라 함수 자체를 돌려준다


@pytest.fixture(autouse=True)
def clear_cached():
    jwks.clear_jwks_cache()  # 앞: 다른 파일 테스트가 남긴 캐시를 비운다
    yield  # 여기서 테스트가 실행된다
    jwks.clear_jwks_cache()  # 뒤: 이 테스트가 채운 캐시를 다음 테스트에 남기지 않는다


# ----------------------------------------------------------------------------
# 2. fixture: 가짜 JWKS 받기 (횟수 세기)
#    - _fetch_jwks가 AsyncClient를 안에서 만들어서 httpx.MockTransport를 끼울 자리가 없다.
#      그래서 _fetch_jwks 자체를 바꾼다
# ----------------------------------------------------------------------------


@pytest.fixture
def fake_jwks(keys, monkeypatch):  # 다른 fixture는 데코레이터가 아니라 인자로 받는다
    private_key, _ = keys

    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk["kid"] = KID
    # 이름을 jwks로 하면 import한 jwks 모듈이 가려진다
    jwk_set = jwt.PyJWKSet.from_dict({"keys": [jwk]})

    calls = {"count": 0}  # 테스트가 읽을 받은 횟수

    async def _fake_fetch_jwks() -> jwt.PyJWKSet:  # _fetch_jwks가 async라 같은 모양
        calls["count"] += 1
        return jwk_set

    # 테스트가 끝나면 monkeypatch가 원래 _fetch_jwks로 되돌린다
    monkeypatch.setattr(jwks, "_fetch_jwks", _fake_fetch_jwks)
    return calls


# ----------------------------------------------------------------------------
# 2. fixture: 가짜 Valkey (세션 키 목록)
#    - auth.py가 `from app.clients.valkey import get_valkey`로 이름을 가져왔으므로
#      바꾸는 곳은 auth 모듈의 get_valkey다. app.clients.valkey 쪽을 바꾸면 효과가 없다
#    - autouse: 모든 테스트가 실제 Valkey 대신 이걸 쓴다. 기본은 "s_test 세션이 있음"
#    - 실제 클라이언트(lru_cache)를 만들지 않으므로 테스트마다 이벤트 루프가 바뀌어도 안전하다
# ----------------------------------------------------------------------------
class FakeValkey:
    def __init__(self) -> None:
        self.keys: set[str] = {"auth:session:s_test"}  # 테스트가 add·discard로 바꾼다
        self.error: Exception | None = None  # 넣으면 exists가 이 예외를 던진다 (장애 흉내)

    async def exists(self, *names: str) -> int:  # redis와 같이 "있는 키 개수"를 돌려준다
        if self.error is not None:
            raise self.error
        return sum(name in self.keys for name in names)


@pytest.fixture(autouse=True)
def fake_valkey(monkeypatch):
    fake = FakeValkey()
    monkeypatch.setattr(auth, "get_valkey", lambda: fake)
    return fake


# ----------------------------------------------------------------------------
# 3. 케이스 (verify_session_jwt 직접 호출)
# ----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_valid_token_returns_claims(make_token, fake_jwks):
    """1. 정상 토큰이면 클레임을 돌려준다. 예외가 없어야 하니 pytest.raises를 쓰지 않는다."""
    claims = await verify_session_jwt(make_token())  # make_token은 함수라 () 로 불러야 토큰

    assert claims["sub"] == "1"
    assert fake_jwks["count"] == 1  # 캐시가 비어 있어서 처음 한 번 받았다


# 2~6·8: 토큰 하나만 바꿔서 401(SessionExpiredError)이 나는지. 바꾸는 값만 다르다
@pytest.mark.parametrize(
    "token_args",
    [
        pytest.param({"exp": datetime.now(UTC) - timedelta(seconds=1)}, id="2-exp-past"),
        pytest.param({"iss": "other-issuer"}, id="3-iss-wrong"),
        pytest.param({"aud": "other-audience"}, id="4-aud-wrong"),
        pytest.param({"headers": {"typ": "JWT"}}, id="5-typ-jwt"),
        pytest.param({"headers": {"typ": None}}, id="5-typ-missing"),  # PyJWT: None이면 typ을 뺀다
        pytest.param({"sid": None}, id="8-sid-missing"),  # make_token: None이면 클레임을 뺀다
        pytest.param({"sid": ""}, id="8-sid-empty"),  # require는 통과, auth.py 5번이 거른다
        pytest.param({"sid": 123}, id="8-sid-not-str"),
    ],
)
@pytest.mark.anyio
async def test_invalid_token_raises_session_expired(make_token, fake_jwks, token_args):
    with pytest.raises(SessionExpiredError):
        await verify_session_jwt(make_token(**token_args))


@pytest.mark.anyio
async def test_forged_signature_raises_session_expired(make_token, fake_jwks, keys):
    """6. kid는 정상인데 다른 키로 서명했다. keys[1]이 위조용 키."""
    _, other_key = keys
    with pytest.raises(SessionExpiredError):
        await verify_session_jwt(make_token(key=other_key))


@pytest.mark.anyio
async def test_unknown_kid_refetches_jwks_once(make_token, fake_jwks):
    """7. 모르는 kid면 JWKS를 한 번만 다시 받아 보고, 그래도 없으면 401 (명세 151행)."""
    # 캐시를 먼저 채운다. 빈 캐시에서 시작하면 첫 조회가 곧 새로 받기라 "다시 받기"가 안 일어난다
    await verify_session_jwt(make_token())
    assert fake_jwks["count"] == 1

    with pytest.raises(SessionExpiredError):
        await verify_session_jwt(make_token(headers={"kid": "unknown-kid"}))
    assert fake_jwks["count"] == 2  # 딱 한 번만 더 받았다


@pytest.mark.anyio
async def test_malformed_token_fails_before_fetching_jwks(fake_jwks):
    """9. JWT 모양이 아니면 헤더 읽기에서 끝난다. Spring에 JWKS를 요청하지 않는다."""
    with pytest.raises(SessionExpiredError):
        await verify_session_jwt("abc")
    assert fake_jwks["count"] == 0


@pytest.mark.anyio
async def test_jwks_unavailable_is_not_turned_into_401(make_token, monkeypatch):
    """10. JWKS를 못 받으면 503 그대로. 사용자 토큰 문제(401)로 바꾸지 않는다 (명세 262행)."""

    async def _failing_fetch() -> jwt.PyJWKSet:
        raise UpstreamUnavailableError()

    monkeypatch.setattr(jwks, "_fetch_jwks", _failing_fetch)

    with pytest.raises(UpstreamUnavailableError):
        await verify_session_jwt(make_token())


@pytest.mark.anyio
async def test_jwks_cache_expires_after_ten_minutes(make_token, fake_jwks, monkeypatch):
    """11. 10분 안에는 캐시를 쓰고, 지나면 다시 받는다 (명세 151행)."""
    await verify_session_jwt(make_token())
    await verify_session_jwt(make_token())
    assert fake_jwks["count"] == 1  # 두 번째는 캐시

    # 기다리지 않고 받은 시각을 601초 전으로 돌린다. time.monotonic은 바꾸지 않는다(asyncio도 씀)
    monkeypatch.setattr(jwks, "_fetched_at", jwks._fetched_at - 601)
    await verify_session_jwt(make_token())
    assert fake_jwks["count"] == 2


@pytest.mark.anyio
async def test_logged_out_session_raises_session_expired(make_token, fake_jwks, fake_valkey):
    """14. 서명은 정상인데 세션 키가 없다(로그아웃) → 401 (API 명세 v2.1 28행)."""
    fake_valkey.keys.discard("auth:session:s_test")

    with pytest.raises(SessionExpiredError):
        await verify_session_jwt(make_token())


@pytest.mark.anyio
async def test_other_session_key_does_not_count(make_token, fake_jwks, fake_valkey):
    """15. 같은 회원의 다른 기기 세션만 있으면 이 토큰은 401. 키는 sid 단위다."""
    fake_valkey.keys = {"auth:session:s_other"}

    with pytest.raises(SessionExpiredError):
        await verify_session_jwt(make_token())


@pytest.mark.anyio
async def test_valkey_unavailable_is_not_turned_into_401(make_token, fake_jwks, fake_valkey):
    """16. Valkey에 접속하지 못하면 503. 로그아웃(401)으로 바꾸지 않는다 (10번과 같은 이유)."""
    fake_valkey.error = RedisConnectionError("down")

    with pytest.raises(UpstreamUnavailableError):
        await verify_session_jwt(make_token())


# ----------------------------------------------------------------------------
# 4. 라우트 케이스 (client fixture는 tests/conftest.py. TestClient라 async 아님)
#    Valkey가 꺼져 있어도 된다: 401은 start_run(Valkey 사용)보다 먼저 난다 (runs.py 159~162행)
# ----------------------------------------------------------------------------

RUN_URL = "/ai/v1/tools/recommend_regions/runs"
RUN_BODY = {"clientRunId": "r1", "input": {}}


def test_run_without_cookie_returns_login_required(client: TestClient):
    """12. 세션 쿠키 없음 → 401 LOGIN_REQUIRED (명세 238행)."""
    res = client.post(RUN_URL, json=RUN_BODY)

    assert res.status_code == 401
    assert res.json()["code"] == "LOGIN_REQUIRED"


def test_run_with_malformed_cookie_returns_session_expired(client: TestClient, fake_jwks):
    """13. 쿠키가 JWT 모양이 아님 → 401 SESSION_EXPIRED (명세 237행). JWKS는 안 받는다."""
    client.cookies.set("session", "abc.def.ghi")  # 쿠키 이름 기본값 (SpringSettings)
    res = client.post(RUN_URL, json=RUN_BODY)

    assert res.status_code == 401
    assert res.json()["code"] == "SESSION_EXPIRED"
    assert fake_jwks["count"] == 0


@pytest.mark.anyio
async def test_risk_analysis_rejects_guest_cookie():
    """17. 위험분석은 회원 전용이다. 비회원 쿠키만 있으면 401 LOGIN_REQUIRED."""
    request = Request({"type": "http", "headers": [(b"cookie", b"guest=g_1")]})

    with pytest.raises(LoginRequiredError):
        await require_member(request)
