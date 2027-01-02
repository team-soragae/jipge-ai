"""서울 밖 지역의 공고를 물었는지 본다. (Part: 에이전트 / 담당: 소민)

서비스 지역은 서울 25개 구다(D-10). 서울 밖 지역은 구 코드로 바꿀 수 없어 조건에서 빠지고,
그대로 두면 부산을 물어도 서울 공고를 답으로 보여 준다. LLM이 지역을 뽑지 않을 때도 있어
("부산 공고 찾아줘") 문장도 함께 본다.
"""

import re

from app.agent.intent import SEOUL_SIGUNGU_CODES, Intent, Scope, SlotPath, convert_slot

OUTSIDE_TEXT = "현재는 서울 지역만 지원해요. 서울 전체에서 신청할 수 있는 공고를 찾아드릴까요?"
SEOUL_ONLY_TEXT = "현재는 서울 지역만 지원해서 서울 공고만 찾아봤어요."

# 앞 글자가 한글이면 다른 말의 일부다. "세종대"처럼 학교·도로 이름도 뺀다
OTHER_SIDO = re.compile(
    r"(?<![가-힣])(?:부산|대구|인천|광주|대전|울산|세종|경기|강원|충청|충북|충남"
    r"|전라|전북|전남|경상|경북|경남|제주)(?!대)"
)

# "수원"처럼 "시"를 빼고 말하는 경기도의 시. LLM이 지역으로 뽑은 값에서만 본다
GYEONGGI_CITIES = frozenset(
    [
        "수원",
        "성남",
        "고양",
        "용인",
        "부천",
        "안산",
        "안양",
        "남양주",
        "화성",
        "평택",
        "의정부",
        "시흥",
        "파주",
        "김포",
        "광명",
        "광주",
        "군포",
        "오산",
        "이천",
        "양주",
        "구리",
        "안성",
        "포천",
        "의왕",
        "하남",
        "여주",
        "동두천",
        "과천",
    ]
)


def asks_outside_seoul(text: str, intent: Intent) -> tuple[bool, bool]:
    """(서울 밖을 물었는지, 서울도 함께 물었는지)를 돌려준다."""
    slots = [
        slot
        for slot in intent.slots
        if slot.path == SlotPath.REGION_SIGUNGUCODES and slot.scope == Scope.CONDITIONS
    ]
    names_other_sido = OTHER_SIDO.search(text) is not None
    outside = names_other_sido or any(
        _is_other_city(slot.value) for slot in slots if convert_slot(slot) is None
    )
    # "부산 강서구"를 LLM이 "강서구"로만 뽑을 수 있다. 다른 시도를 말했으면 구 이름을 믿지 않는다
    has_seoul_district = not names_other_sido and any(convert_slot(slot) for slot in slots)
    return outside, "서울" in text or has_seoul_district


def _is_other_city(value: str) -> bool:
    """ "수원시", "분당구"처럼 서울이 아닌 시·군·구인지 본다. "신림동"은 서울일 수 있어 아니다."""
    return any(
        word in GYEONGGI_CITIES
        or (
            len(word) > 1
            and word.endswith(("시", "군", "구"))
            and not word.startswith("서울")
            and word not in SEOUL_SIGUNGU_CODES
        )
        for word in value.split()
    )
