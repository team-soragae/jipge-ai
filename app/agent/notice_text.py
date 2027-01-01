"""공고 내용 질문("행복주택 소득 기준이 뭐야?") 처리. (Part: 에이전트 / 담당: 소민)

Tool이 찾은 공고 문단과 출처를 그대로 보여 준다. LLM이 답을 새로 쓰지 않으므로 공고에 없는
내용을 지어내지 않는다(REQ-035). 카드와 저장 결과는 만들지 않는다(공통 계약 7.4절).
"""

import re
from typing import Any

from app.agent.intent import Intent, SlotPath

MAX_PASSAGES = 2  # 답변에 보여 주는 문단 수
# 한 공고 안에서만 찾는 기능이 Tool에 없다. 최대로 받아서 그 공고의 문단만 고른다
ONE_NOTICE_TOP_K = 10
MAX_QUESTION_CHARS = 500  # Tool이 받는 길이
# 앞에서 본 공고를 가리키는 말. 띄어쓰기 없이 적는다
POINTING_WORDS = ("이공고", "그공고", "저공고", "해당공고", "이거", "그거", "이건")
# 안내 페이지의 문서명은 `[포털 안내] `처럼 시작한다(policy_search_notices 명세 5절)
GUIDE_TITLE = re.compile(r"^\[[^\]]*안내\] ")
# "240만원", "3,600만 원". "1인 가구"의 숫자는 지우지 않는다
MONEY = re.compile(r"\d[\d,.]*\s*(?:(?:억|천만|백만|만)\s*원?|원)")
CARD_COUNT = re.compile(r"^공고 \d+건: ")

NO_PASSAGE_TEXT = (
    "공고 자료에서 관련 내용을 찾지 못했어요. 공고 카드에서 제목을 누르면 원문을 볼 수 있어요."
)
GUIDE_NOTE = "안내 페이지의 내용이 공고문과 다르면 공고문을 따라 주세요."


def points_to_notice(text: str) -> bool:
    """ "이 공고"처럼 앞에서 본 공고를 가리키는지 본다."""
    normalized = text.replace(" ", "")
    return any(word in normalized for word in POINTING_WORDS)


def shown_titles(card: dict[str, Any] | None) -> list[str]:
    """마지막 공고 카드에 나온 공고 이름. 최근 대화에는 카드의 요약 문장만 있어 거기서 꺼낸다.

    요약 모양은 cards.py의 build_notice_card가 정한다. 공고 카드가 아니면 [].
    """
    summary = (card or {}).get("fallbackText") or ""
    if not card or card["type"] != "NoticeListCard" or not CARD_COUNT.match(summary):
        return []
    items = CARD_COUNT.sub("", summary).split(" / ")
    return [item.rsplit("(", 1)[0] for item in items]


def ask_which_notice(titles: list[str]) -> str:
    """어느 공고인지 묻는다. 의도 분석은 이번 문장만 보므로 이름을 넣은 예시를 보여 준다."""
    example = "예: '행복주택 공고의 신청 자격 알려줘'"
    if not titles:
        return f"어느 공고인지 이름을 함께 말씀해 주세요. {example}"
    names = "\n".join(f"- {title}" for title in titles)
    return f"어느 공고인지 이름을 함께 말씀해 주세요. {example}\n{names}"


def make_question(text: str, intent: Intent, title: str | None) -> str:
    """검색할 질문을 만든다. 본인 소득 금액은 뺀다(명세 4절: 개인정보를 넣지 않는다)."""
    incomes = [s for s in intent.slots if s.path == SlotPath.INCOME_HOUSEHOLDMONTHLYKRW]
    if incomes:
        text = MONEY.sub("", text)
        for slot in incomes:
            text = text.replace(slot.value, "")
    question = f"{title} {text}" if title else text
    return question[:MAX_QUESTION_CHARS]


def count_to_search(title: str | None) -> int:
    """Tool에 달라고 할 문단 수. 공고를 정하지 않았으면 보여 줄 만큼만 받는다."""
    return MAX_PASSAGES if title is None else ONE_NOTICE_TOP_K


def describe_passages(result: dict[str, Any], title: str | None) -> str:
    """찾은 문단을 비슷한 순서로 보여 준다. title이 있으면 그 공고의 문단만 쓴다.

    Tool은 관련이 적어도 가장 비슷한 문단을 준다. 그래서 없을 수도 있다고 알린다.
    """
    passages = [
        passage
        for passage in result["data"]["passages"]
        # 카드 요약의 이름은 길면 잘려 있다
        if title is None or passage["notice_title"].startswith(title)
    ][:MAX_PASSAGES]
    if not passages:
        return NO_PASSAGE_TEXT
    # 같은 질문에 공고문과 안내 페이지가 함께 나오면 공고문을 먼저 보여 준다
    passages.sort(key=_is_guide)
    parts = [
        "공고 자료에서 질문과 가장 비슷한 부분이에요. "
        "찾으시는 내용이 아니라면 공고 자료에 없는 내용일 수 있어요.",
        *map(_describe_passage, passages),
    ]
    if any(map(_is_guide, passages)):
        parts.append(GUIDE_NOTE)
    return "\n\n".join(parts)


def _is_guide(passage: dict[str, Any]) -> bool:
    return GUIDE_TITLE.match(passage["source_title"]) is not None


def _describe_passage(passage: dict[str, Any]) -> str:
    place = [passage["source_title"]]
    if passage["page"] is not None:
        place.append(f"{passage['page']}쪽")
    if passage["clause"]:
        place.append(passage["clause"])
    # 자르지 않는다. 표나 조건의 뒷부분이 사라진다. 문단은 적재할 때 이미 나눠 두었다
    return f"■ {', '.join(place)}\n{passage['content'].strip()}\n원문: {passage['url']}"
