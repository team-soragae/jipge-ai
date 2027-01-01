"""하루에 부를 수 있는 LLM 호출 수 제한. (Part: 에이전트 / 담당: 소민)

사용자별 질문 횟수는 Spring이 막는다. 여기서는 서비스 전체의 비용을 막는다(Refs #69).
턴이 아니라 호출을 센다. 실패한 호출도 과금될 수 있어 센다.
"""

import logging

from redis.exceptions import RedisError

from app.agent.tool_runner import today_kst
from app.clients.valkey import get_valkey

logger = logging.getLogger(__name__)

CALLS_KEY = "llm:calls:{date}"  # 한국 날짜. 자정이 지나면 새 키로 다시 센다
CALLS_TTL_SECONDS = 2 * 24 * 60 * 60

# 확인과 더하기를 한 번에 한다. 나누면 동시에 온 요청이 함께 통과해 상한을 넘는다
_TAKE_CALL = """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
if used >= tonumber(ARGV[1]) then return 0 end
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""


class LLMCallBlockedError(Exception):
    """LLM을 부르지 않기로 했다. 키워드 분류로 대신하지 않고 턴을 실패로 끝낸다."""


class LLMCallLimitError(LLMCallBlockedError):
    """오늘 쓸 수 있는 호출을 모두 썼다."""


class LLMCallCountError(LLMCallBlockedError):
    """Valkey 오류로 횟수를 세지 못했다. 세지 못한 채 부르면 비용을 막을 수 없다."""


async def take_llm_call(limit: int) -> None:
    """LLM을 부르기 직전에 1회를 쓴다. 남은 횟수가 없으면 LLMCallLimitError를 낸다."""
    key = CALLS_KEY.format(date=today_kst().isoformat())
    try:
        allowed = await get_valkey().eval(_TAKE_CALL, 1, key, limit, CALLS_TTL_SECONDS)
    except (RedisError, OSError) as exc:
        raise LLMCallCountError from exc
    if not allowed:
        logger.warning("하루 LLM 호출 상한에 도달함 limit=%d", limit)
        raise LLMCallLimitError
