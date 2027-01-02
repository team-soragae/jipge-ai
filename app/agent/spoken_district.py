"""공고를 찾을 때 LLM이 빠뜨린 구를 문장에서 찾아 채운다. (Part: 에이전트 / 담당: 소민)

LLM은 같은 문장에서도 구를 빠뜨릴 때가 있다("동대문구 지원정책 알려줘" 12번 중 4번, 2027-01-02).
구가 빠지면 오류 없이 서울 전체 공고를 보여 주게 된다. 구 이름은 25개로 정해져 있어 문장에서
그대로 찾을 수 있다. LLM이 지역을 하나라도 뽑았으면 그 결과를 따른다.
"""

import logging
import re

from app.agent.intent import (
    SEOUL_SIGUNGU_CODES,
    SIGUNGU_PATHS,
    Intent,
    Period,
    Scope,
    SlotItem,
    SlotPath,
    TaskName,
    Unit,
)
from app.agent.service_area import OTHER_SIDO

logger = logging.getLogger(__name__)

# 앞 글자가 한글이면 다른 말의 일부다. "서울강서구"는 붙여 쓴 말이라 받는다.
# "강서구청", "강서구민", "중구난방"은 구를 찾아 달라는 말이 아니다
DISTRICT = re.compile(
    rf"(?<![가-힣])(?:서울(?:특별)?시?)?({'|'.join(SEOUL_SIGUNGU_CODES)})(?!청|민|난방)"
)
# 구 이름 바로 앞뒤의 말로, 공고를 찾을 곳이 아닌 구를 가린다
NOT_HERE_BEFORE = re.compile(r"(?:집|직장|회사|학교)(?:이|은|는|가)\s*$")
NOT_HERE_AFTER = re.compile(
    r"(?:은|는|이|가|을|를)?\s*(?:말고|빼고|빼줘|제외|아니|외에|싫)"
    r"|에?서?\s*(?:사는|살고\s*있|살아|살지만|거주\s*(?:중|하고\s*있|하는)|자취)"
)
# "강서구랑 관악구 말고"처럼 구를 나란히 이은 말
JOINED = re.compile(r"\s*(?:이?랑|와|과|하고|이?나|및|,|·)?\s*")


def find_spoken_districts(text: str) -> list[str]:
    """공고를 찾아 달라고 말한 서울의 구 이름을 말한 순서대로 돌려준다."""
    matches = list(DISTRICT.finditer(text))
    skipped = [
        NOT_HERE_BEFORE.search(text[: match.start()]) is not None
        or NOT_HERE_AFTER.match(text, match.end()) is not None
        for match in matches
    ]
    # 나란히 이은 구는 마지막 구 뒤에 붙은 말을 함께 따른다. 그래서 뒤에서부터 본다
    for i in reversed(range(len(matches) - 1)):
        if JOINED.fullmatch(text, matches[i].end(), matches[i + 1].start()):
            skipped[i] = skipped[i] or skipped[i + 1]
    names = [match[1] for match, skip in zip(matches, skipped, strict=True) if not skip]
    return list(dict.fromkeys(names))


def fill_notice_districts(text: str, intent: Intent) -> Intent:
    """공고 찾기인데 LLM이 지역을 하나도 뽑지 않았으면, 문장에서 말한 구를 조건에 넣는다."""
    if intent.task != TaskName.FIND_NOTICES:
        return intent
    if any(slot.path in SIGUNGU_PATHS for slot in intent.slots):
        return intent
    if OTHER_SIDO.search(text):
        return intent  # "부산 강서구"는 서울 강서구가 아니다
    names = find_spoken_districts(text)
    if not names:
        return intent
    logger.info("LLM이 빠뜨린 구를 문장에서 채운다: %d개", len(names))
    filled = [
        SlotItem(
            scope=Scope.CONDITIONS,
            path=SlotPath.REGION_SIGUNGUCODES,
            value=name,
            unit=Unit.NONE,
            period=Period.NONE,
        )
        for name in names
    ]
    return intent.model_copy(update={"slots": [*intent.slots, *filled]})
