"""공고문 청크 나누기 테스트. (ai #53, REQ-035)

PDF 없이 합성 텍스트로 확인한다.
"""

import re

from app.domains.policy.chunking import CLAUSE_MAX, HeadingRule, chunk_pages, clean_lines

SECTION = HeadingRule(0, re.compile(r"^(?P<label>[1-9]\.\s+\S.*)$"))
BOX = HeadingRule(1, re.compile(r"^(?P<label>□\s*\S.*)$"))
FAQ_Q = HeadingRule(1, re.compile(r"^(?P<label>Q\d+)(\s|$)"), pull_previous_line=True)

BODY = "가" * 100  # min_chars(80)보다 긴 본문 줄


def test_clean_lines_drops_page_numbers_and_private_use_chars() -> None:
    text = "\uf000 신청자격 관련 Q&A\n\n- 3 -\n27\n본문"
    assert clean_lines(text) == ["신청자격 관련 Q&A", "본문"]


def test_clean_lines_drops_document_specific_lines() -> None:
    assert clean_lines("Q A\n&\n본문", [re.compile(r"^Q A$"), re.compile(r"^&$")]) == ["본문"]


def test_heading_starts_new_chunk_with_clause_path() -> None:
    page = f"1. 사업 개요\n{BODY}\n2. 신청 자격\n□ 자격 요건\n{BODY}"
    chunks = chunk_pages([(3, page)], [SECTION, BOX])
    assert [c.clause for c in chunks] == ["1. 사업 개요", "2. 신청 자격 > □ 자격 요건"]
    assert all(c.page == 3 for c in chunks)
    assert chunks[1].content.startswith("2. 신청 자격\n□ 자격 요건\n")


def test_higher_heading_clears_lower_levels() -> None:
    page = f"1. 개요\n□ 사업명\n{BODY}\n2. 자격\n{BODY}"
    chunks = chunk_pages([(1, page)], [SECTION, BOX])
    assert chunks[-1].clause == "2. 자격"


def test_label_stops_at_colon() -> None:
    chunks = chunk_pages([(1, f"□ 사 업 명 : 2026년 사업\n{BODY}")], [BOX])
    assert chunks[0].clause == "□ 사 업 명"


def test_chunks_do_not_cross_pages_but_clause_carries_over() -> None:
    chunks = chunk_pages([(1, f"1. 개요\n{BODY}"), (2, "짧은 본문")], [SECTION])
    assert [(c.page, c.clause) for c in chunks] == [(1, "1. 개요"), (2, "1. 개요")]


def test_short_fragment_is_merged_into_next_chunk() -> None:
    page = f"1. 개요\n2. 자격\n{BODY}"
    chunks = chunk_pages([(1, page)], [SECTION])
    assert len(chunks) == 1
    assert chunks[0].content.startswith("1. 개요\n2. 자격")
    assert chunks[0].clause == "2. 자격"


def test_long_text_is_split_under_max_chars() -> None:
    lines = "\n".join(["나" * 300] * 5 + ["다" * 2000])
    chunks = chunk_pages([(1, lines)], [], max_chars=800)
    assert len(chunks) > 1
    assert all(len(c.content) <= 800 for c in chunks)
    assert "".join(c.content.replace("\n", "") for c in chunks) == lines.replace("\n", "")


def test_clause_is_truncated_to_column_size() -> None:
    page = f"1. {'가' * 40}\n□ {'나' * 40}\n{BODY}"
    chunks = chunk_pages([(1, page)], [SECTION, BOX])
    assert chunks[0].clause is not None
    assert len(chunks[0].clause) <= CLAUSE_MAX


def test_faq_question_first_line_is_pulled_into_question_chunk() -> None:
    page = (
        "연령은 생일 기준인가요?\nQ1\n출생연도 기준인가요?\n"
        f"◦ 출생연도 기준입니다.{BODY}\n"
        "군 복무기간을 고려한다는 것이\nQ2\n무엇인가요?\n◦ 답변입니다."
    )
    chunks = chunk_pages([(10, page)], [FAQ_Q])
    assert [c.clause for c in chunks] == ["Q1", "Q2"]
    assert chunks[0].content.startswith("연령은 생일 기준인가요?\nQ1")
    assert chunks[1].content.startswith("군 복무기간을 고려한다는 것이\nQ2")


def test_faq_does_not_pull_previous_answer_ending() -> None:
    page = f"질문 줄\nQ1\n◦ 답변{BODY} 끝입니다.\nQ2 외국인도 신청할 수 있나요?\n◦ 안 됩니다."
    chunks = chunk_pages([(10, page)], [FAQ_Q])
    assert chunks[0].content.endswith("끝입니다.")
    assert chunks[1].content.startswith("Q2 외국인도")


def test_text_before_first_heading_has_no_clause() -> None:
    chunks = chunk_pages([(1, f"서울특별시 공고\n{BODY}\n1. 개요\n{BODY}")], [SECTION])
    assert chunks[0].clause is None
    assert chunks[1].clause == "1. 개요"


def test_control_chars_are_removed() -> None:
    """일부 PDF의 NUL 문자는 PostgreSQL 텍스트에 넣을 수 없어 지운다 (ai #52)."""
    assert clean_lines("가\x00나\x07다") == ["가나다"]


def test_table_header_is_repeated_when_table_is_split() -> None:
    """표 중간에서 잘리면 뒤 청크 맨 앞에 표 머리글을 붙인다 (ai #52)."""
    header = "순위 | 소득요건 | 자산요건"
    rows = [f"{i}순위 | 월평균소득 {i}00% 이하 | " + "가" * 60 for i in range(1, 9)]
    chunks = chunk_pages([(None, "\n".join([header, *rows]))], [], max_chars=300)
    assert len(chunks) > 1
    assert all(c.content.splitlines()[0] == header for c in chunks)
    assert all(c.page is None for c in chunks)


def test_table_header_not_added_after_table_ends() -> None:
    lines = ["순위 | 기준", "1순위 | 100%", "표가 끝난 뒤 본문 " + "가" * 80, "나" * 90]
    chunks = chunk_pages([(1, "\n".join(lines))], [], max_chars=120)
    assert chunks[-1].content.splitlines()[0] != "순위 | 기준"


def test_table_row_with_multiline_cell_is_not_split() -> None:
    """칸 안 글이 여러 줄인 행은 통째로 다음 청크로 넘긴다 (chunk-v2). 청년안심주택 안내 표 모양."""
    header = "순위 | 자격 | 소득요건 | 자산요건"
    lines = [
        "설명 " + "가" * 70,
        header,
        "1순위 | · 생계·의료·주거급여 수급자 가구",
        "· 보호대상 한부모 가족",
        "· 차상위계층 가구 | 순위자격을 입증하면 소득·자산 심사 없음",
        "2순위 | 일반 | 본인과 부모의 월평균소득 100% 이하 | 34,500만원 이하",
    ]
    chunks = chunk_pages([(1, "\n".join(lines))], [], max_chars=140)
    contents = [c.content.splitlines() for c in chunks]
    # 칸 안 둘째 줄(·로 시작)로 시작하는 청크가 없다. 행 머리와 떨어지지 않았다
    assert all(not c[0].startswith("·") for c in contents)
    row = next(c for c in contents if "1순위 | · 생계·의료·주거급여 수급자 가구" in c)
    assert row[0] == header
    assert "· 보호대상 한부모 가족" in row
    # 머리글만 앞 청크 끝에 남지 않는다
    assert all(c[-1] != header for c in contents)
    assert any(c[0] == header and any(x.startswith("2순위") for x in c) for c in contents)
