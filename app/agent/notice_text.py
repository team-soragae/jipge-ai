"""공고 내용 질문("행복주택 소득 기준이 뭐야?") 처리. (Part: 에이전트 / 담당: 소민)

Tool이 찾은 공고 문단을 LLM이 짧게 요약하고(notice_llm.py), 원문 링크는 코드가 붙인다.
답변 규칙은 docs/agent/prompt-policy.md 5.2절을 따른다.
카드와 저장 결과는 만들지 않는다(공통 계약 7.4절).
"""

import re
from typing import Any

from app.agent.intent import Intent, SlotPath

MAX_PASSAGES = 2  # 질문과 비슷한 순서로 고르는 문단 수
# 고른 문단과 같은 쪽이라 함께 쓰는 문단 수. LLM에 보내는 글이 너무 길어지지 않게 막는다
MAX_SAME_PAGE = 3
# Tool이 받는 최대. 같은 공고나 같은 쪽만 찾는 기능이 Tool에 없어, 많이 받아서 고른다
SEARCH_TOP_K = 10
MAX_QUESTION_CHARS = 500  # Tool이 받는 길이
# 앞에서 본 공고를 가리키는 말. 띄어쓰기 없이 적는다
POINTING_WORDS = ("이공고", "그공고", "저공고", "해당공고", "이거", "그거", "이건")
# 안내 페이지의 문서명은 `[포털 안내] `처럼 시작한다(policy_search_notices 명세 5절)
GUIDE_TITLE = re.compile(r"^\[[^\]]*안내\] ")
# "240만원", "3,600만 원". "1인 가구"의 숫자는 지우지 않는다
MONEY = re.compile(r"\d[\d,.]*\s*(?:(?:억|천만|백만|만)\s*원?|원)")
# LLM이 한 줄에 이어 쓴 목록. "기준이에요. - 1순위: …"
INLINE_ITEM = re.compile(r"(?<=[.:]) +- ")
CARD_COUNT = re.compile(r"^공고 \d+건: ")

NO_PASSAGE_TEXT = (
    "공고 자료에서 관련 내용을 찾지 못했어요. 공고 카드에서 제목을 누르면 원문을 볼 수 있어요."
)
NO_SUMMARY_TEXT = "답을 짧게 정리하지 못했어요. 아래 원문에서 확인해 주세요."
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


def choose_passages(result: dict[str, Any], title: str | None) -> list[dict[str, Any]]:
    """답변에 쓸 문단을 비슷한 순서로 고른다. title이 있으면 그 공고의 문단만 쓴다.

    순위 표는 순위마다 다른 문단으로 나뉘어 있다. 한 순위만 말하지 않게, 찾은 문단 중
    고른 문단과 같은 문서, 같은 쪽인 것을 바로 뒤에 함께 넣는다.
    """
    found = [
        passage
        for passage in result["data"]["passages"]
        # 카드 요약의 이름은 길면 잘려 있다
        if title is None or passage["notice_title"].startswith(title)
    ]
    picked, rest = found[:MAX_PASSAGES], found[MAX_PASSAGES:]
    pages = [_page_of(passage) for passage in picked]
    same_page = [p for p in rest if p["page"] is not None and _page_of(p) in pages][:MAX_SAME_PAGE]
    passages = sorted(picked + same_page, key=lambda p: pages.index(_page_of(p)))
    # 같은 질문에 공고문과 안내 페이지가 함께 나오면 공고문을 먼저 쓴다
    return sorted(passages, key=_is_guide)


def compose_notice_answer(answer: str, passages: list[dict[str, Any]]) -> str:
    """LLM의 짧은 답 뒤에 원문 링크를 붙인다. passages는 답에 쓴 문단이다."""
    links = dict.fromkeys(passage["url"] for passage in passages)  # 같은 문서는 한 번만 쓴다
    return _add_guide_note(
        [INLINE_ITEM.sub("\n- ", answer.strip())],
        [f"원문: {url}" for url in links],
        passages,
    )


def point_to_source(passages: list[dict[str, Any]]) -> str:
    """LLM 답을 쓸 수 없을 때 어느 문서의 몇 쪽을 보면 되는지 알린다."""
    pages: dict[tuple[str, str], list[int]] = {}
    for passage in passages:
        found = pages.setdefault((passage["source_title"], passage["url"]), [])
        if passage["page"] is not None and passage["page"] not in found:
            found.append(passage["page"])
    sources = [
        f"원문: {', '.join([name, *(f'{page}쪽' for page in found)])}\n{url}"
        for (name, url), found in pages.items()
    ]
    return _add_guide_note([NO_SUMMARY_TEXT], sources, passages)


def _add_guide_note(texts: list[str], sources: list[str], passages: list[dict[str, Any]]) -> str:
    if any(map(_is_guide, passages)):
        texts = [*texts, GUIDE_NOTE]
    return "\n\n".join([*texts, "\n".join(sources)])


def _page_of(passage: dict[str, Any]) -> tuple[str, str, int | None]:
    return passage["notice_id"], passage["source_title"], passage["page"]


def name_document(passage: dict[str, Any]) -> str:
    """LLM에 알려 줄 문서 이름. "[포털 안내] 행복주택" → "행복주택 안내 페이지"."""
    title = passage["source_title"]
    return f"{GUIDE_TITLE.sub('', title)} 안내 페이지" if _is_guide(passage) else title


def _is_guide(passage: dict[str, Any]) -> bool:
    return GUIDE_TITLE.match(passage["source_title"]) is not None
