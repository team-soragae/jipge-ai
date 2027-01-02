"""위험분석 보고서 질문("근저당이 왜 확인 필요야?") 처리. (Part: 에이전트 / 담당: 소민)

등급, 이유, 확인할 일, 법령 출처는 Tool이 준 값을 코드가 그대로 붙인다(NFR-014).
LLM은 질문에 대한 짧은 답과 조항 설명만 쓴다(report_llm.py). 쓸 수 없으면 빼고 보여 준다.
답변 규칙은 docs/agent/prompt-policy.md 5.1절을 따른다.
카드와 저장 결과는 만들지 않는다(contract_get_report 명세 7절).
"""

import re
from typing import Any

from app.agent.notice_text import MAX_QUESTION_CHARS, MONEY

REPORT_CARD_TYPE = "RiskReportCard"

# 질문에 나온 말 → 보고서에서 꺼낼 부분(명세 4절). 띄어쓰기 없이 적는다
# 앞에서 찾은 말은 지우고 다음을 찾는다. "가압류"가 "압류"로도 잡히지 않게 긴 말을 먼저 둔다
SECTION_KEYWORDS: list[tuple[str, str]] = [
    ("가압류", "FINDING:PROVISIONAL_SEIZURE"),
    ("압류", "FINDING:SEIZURE"),
    ("경매", "FINDING:AUCTION"),
    ("가등기", "FINDING:PROVISIONAL_REGISTRATION"),
    ("임차권", "FINDING:LEASE_REGISTRATION"),
    ("신탁", "FINDING:TRUST"),
    ("근저당", "FINDING:MORTGAGE"),
    ("채권최고액", "FINDING:MORTGAGE"),
    ("전세권", "FINDING:JEONSE_RIGHT"),
    ("보증금비율", "DEPOSIT_RATIO"),
    ("전세가율", "DEPOSIT_RATIO"),
    ("시세", "DEPOSIT_RATIO"),
    ("용도", "FINDING:BUILDING_USE"),
    ("주소", "FINDING:ADDRESS_MATCH"),
    ("체납", "UNCHECKED_ITEMS"),
    ("위반건축물", "UNCHECKED_ITEMS"),
    ("선순위", "UNCHECKED_ITEMS"),
]
# 답변에 넣는 고지의 앞부분(prompt-policy 5.1절). Tool은 고지를 코드 없이 문장으로만 준다
NOTICE_STARTS = ("AI 답변은 참고용", "발급한 지 1개월이 지난")
# 금액, 도로명 주소, 지번, 동·호수, 주민번호·전화번호처럼 긴 번호
PRIVATE_PATTERNS = (
    MONEY,
    re.compile(r"[가-힣\d]+(?:로|길)\s*\d+(?:-\d+)?"),
    re.compile(r"[가-힣]+\d*동\s*\d+(?:-\d+)?(?:번지)?"),
    re.compile(r"\d+\s*(?:동|호)(?![가-힣])"),
    re.compile(r"\d[\d-]{5,}"),
)

NO_REPORT_TEXT = (
    "이 대화에서 분석한 위험분석 결과가 없어요. "
    "'등기부 위험분석 해줘'라고 말씀하시면 입력 카드를 보여 드릴게요.\n"
    "위험분석 탭에서 분석한 결과는 위험분석 이력에서 확인해 주세요."
)
DIFFERENT_ADDRESS_TEXT = (
    "먼저 확인해 주세요. 올린 등기부의 주소가 계약할 집과 달라요. "
    "아래 내용은 계약할 집의 내용이 아닐 수 있어요."
)
NO_LAW_TEXT = "질문과 관련된 법령은 찾지 못했어요."
UNKNOWN_TEXT = "'확인 불가'는 위험이 없다는 뜻이 아니에요."


def find_report_id(state: dict[str, Any]) -> str | None:
    """이 대화에서 가장 최근에 나온 보고서의 결과 ID. 없으면 None(명세 9절).

    위험분석 카드는 Spring이 턴을 접수할 때 shownResults에 합쳐 준다.
    """
    ids = [
        shown["resultId"]
        for shown in state.get("shownResults") or []
        if shown.get("type") == REPORT_CARD_TYPE and shown.get("resultId")
    ]
    return ids[-1] if ids else None


def choose_sections(text: str) -> list[str]:
    """질문에 나온 항목만 고른다. 없으면 []이고, Tool이 문제가 된 항목을 모두 준다."""
    rest = text.replace(" ", "")
    sections = []
    for keyword, section in SECTION_KEYWORDS:
        if keyword in rest:
            rest = rest.replace(keyword, " ")
            sections.append(section)
    return list(dict.fromkeys(sections))


def hide_private(text: str) -> str:
    """질문에서 금액, 상세 주소, 긴 번호를 뺀다. 법령 검색과 LLM에는 이 문장만 보낸다.

    사람 이름은 코드로 가려낼 수 없어 남을 수 있다.
    """
    for pattern in PRIVATE_PATTERNS:
        text = pattern.sub(" ", text)
    return " ".join(text.split())[:MAX_QUESTION_CHARS]


def clean_summary(data: dict[str, Any]) -> str:
    """보고서 요약. "아래"는 보고서 화면을 가리키는 말이라 뺀다."""
    return data["summary"].replace('아래 "', '"')


def describe_report(data: dict[str, Any]) -> str:
    """LLM 없이 Tool이 준 보고서 내용으로 답변을 만든다. LLM 답을 쓸 수 없을 때 쓴다."""
    return _wrap(data, [f"{_headline(data)}\n{clean_summary(data)}", *_details(data), NO_LAW_TEXT])


def compose_answer(
    data: dict[str, Any], answer: str, laws: list[tuple[dict[str, Any], str]]
) -> str:
    """LLM의 짧은 답 뒤에 Tool의 설명을 그대로 붙인다. laws는 (고른 조항, LLM의 설명)이다."""
    sources = [
        f"- {law['law_name']} {law['article']}({law['title']}): {text.strip()}\n{law['url']}"
        for law, text in laws
    ]
    return _wrap(
        data,
        [
            f"{_headline(data)}\n{answer.strip()}",
            *_details(data),
            "\n".join(["관련 법령", *sources]) if sources else NO_LAW_TEXT,
        ],
    )


def _details(data: dict[str, Any]) -> list[str]:
    """항목별 등급·이유·확인할 일과, 따로 확인할 항목. Tool의 문장을 바꾸지 않는다."""
    parts = [_describe_finding(finding) for finding in data["findings"]]
    if any(finding["level"] == "UNKNOWN" for finding in data["findings"]):
        parts.append(UNKNOWN_TEXT)
    if data["unchecked_items"]:
        items = "\n".join(f"- {item}" for item in data["unchecked_items"])
        parts.append(f"등기부만으로 확인할 수 없어 따로 확인할 항목이에요.\n{items}")
    return parts


def _headline(data: dict[str, Any]) -> str:
    place = f"{data['address_masked']} 집의 " if data["address_masked"] else ""
    return f"{place}위험분석 결과는 '{data['overall_level_label']}' 판정이에요."


def _wrap(data: dict[str, Any], parts: list[str]) -> str:
    """주소가 다르다는 안내는 맨 앞에, 고지는 맨 뒤에 붙인다."""
    if any(f["code"] == "ADDRESS_MATCH" and f["level"] == "SIGNAL" for f in data["findings"]):
        parts = [DIFFERENT_ADDRESS_TEXT, *parts]
    notices = [text for text in data["notices"] if text.startswith(NOTICE_STARTS)]
    if notices:
        parts = [*parts, "\n".join(notices)]
    return "\n\n".join(parts)


def _describe_finding(finding: dict[str, Any]) -> str:
    lines = [f"■ {finding['title']}: {finding['level_label']}", finding["explanation"]]
    if finding["action"]:
        lines.append(finding["action"])
    return "\n".join(lines)
