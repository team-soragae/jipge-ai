"""적재 목록(sources.yaml)과 문서 읽기 테스트. 실제 PDF·DB·API 없이 합성 파일로. (ai #52)"""

import zipfile
from pathlib import Path

import pytest

from app.domains.policy.batch.sources import (
    GUIDE_TITLE_PREFIX,
    GUIDE_TITLE_PREFIXES,
    HEADING_PRESETS,
    TOC_LINE,
    SourceKind,
    find_file,
    load_sources,
    overlapping_spaces,
    read_hwpx,
    read_source,
)
from app.domains.policy.chunking import chunk_pages


def write_yaml(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(body, encoding="utf-8")
    return path


GUIDE_YAML = """
notices:
  - notice_id: GUIDE_TEST
    kind: GUIDE
    provider: SEOUL
    title: 안내
    notice_date: 2027-01-01
    url: https://example.com/g
    sources:
      - file: test.md
        source_title: 청년 안내
"""


def test_repo_sources_yaml_loads() -> None:
    specs = load_sources()
    assert len({s.notice_id for s in specs}) == len(specs)


def test_guide_gets_title_prefix_and_markdown_rules(tmp_path: Path) -> None:
    (spec,) = load_sources(write_yaml(tmp_path, GUIDE_YAML))
    assert spec.kind is SourceKind.GUIDE
    assert spec.policy_id is None
    assert spec.apply_start is None
    src = spec.sources[0]
    assert src.source_title == GUIDE_TITLE_PREFIX + "청년 안내"
    assert src.headings == HEADING_PRESETS["markdown"]


def test_guide_title_prefix_follows_provider(tmp_path: Path) -> None:
    (spec,) = load_sources(write_yaml(tmp_path, GUIDE_YAML.replace("SEOUL", "MOLIT")))
    assert spec.sources[0].source_title == GUIDE_TITLE_PREFIXES["MOLIT"] + "청년 안내"
    assert spec.sources[0].source_title.startswith("[주택도시기금 안내]")


def test_guide_from_unknown_provider_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="안내 문서 제공처"):
        load_sources(write_yaml(tmp_path, GUIDE_YAML.replace("SEOUL", "SH")))


def test_guide_id_must_start_with_guide_prefix(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="GUIDE_"):
        load_sources(write_yaml(tmp_path, GUIDE_YAML.replace("GUIDE_TEST", "TEST")))


def test_unknown_heading_preset_is_rejected(tmp_path: Path) -> None:
    body = GUIDE_YAML.replace("source_title: 청년 안내", "source_title: a\n        headings: 없음")
    with pytest.raises(ValueError, match="headings"):
        load_sources(write_yaml(tmp_path, body))


def test_duplicate_notice_id_is_rejected(tmp_path: Path) -> None:
    body = GUIDE_YAML + GUIDE_YAML.split("notices:\n", 1)[1]
    with pytest.raises(ValueError, match="겹친다"):
        load_sources(write_yaml(tmp_path, body))


def test_find_file_by_folder_glob_and_name(tmp_path: Path) -> None:
    folder = tmp_path / "01_SH_청년매입임대"
    folder.mkdir()
    target = folder / "1_ 모집공고문.pdf"
    target.write_bytes(b"%PDF-1.4")
    (folder / "위임장.hwp").write_bytes(b"x")  # 읽지 않는 형식은 후보에서 뺀다
    assert find_file([tmp_path], "01_SH_청년매입임대/*모집공고문*.pdf") == target
    assert find_file([tmp_path / "없음", tmp_path], "1_ 모집공고문.pdf") == target


def test_find_file_rejects_ambiguous_glob(tmp_path: Path) -> None:
    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"%PDF-1.4")
    with pytest.raises(ValueError, match="여러 개"):
        find_file([tmp_path], "*.pdf")


def test_find_file_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        find_file([tmp_path], "없는파일.pdf")


def test_markdown_headings_become_clause(tmp_path: Path) -> None:
    md = tmp_path / "g.md"
    md.write_text(
        "# 청년안심주택\n\n출처: 서울주거포털 https://x\n수집일: 2027-01-01\n\n"
        "## 입주대상\n" + "만 19~39세 무주택 청년 " * 8,
        encoding="utf-8",
    )
    (spec,) = load_sources(write_yaml(tmp_path, GUIDE_YAML.replace("test.md", "g.md")))
    src = spec.sources[0]
    chunks = chunk_pages(read_source(md, src), src.headings, drop=src.drop)
    assert chunks[-1].clause == "청년안심주택 > 입주대상"
    assert all("수집일" not in c.content for c in chunks)


def test_read_hwpx_keeps_table_paragraphs_once(tmp_path: Path) -> None:
    ns = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'
    xml = (
        f"<hs:sec xmlns:hs='urn:s' {ns}>"
        "<hp:p><hp:run><hp:t>1. 신청자격</hp:t></hp:run></hp:p>"
        "<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>"
        "<hp:p><hp:run><hp:t>1순위</hp:t></hp:run></hp:p>"
        "</hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>"
        "</hs:sec>"
    )
    path = tmp_path / "a.hwpx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Contents/section0.xml", xml)
    assert read_hwpx(path).splitlines() == ["1. 신청자격", "1순위"]


def test_hwp_is_not_readable(tmp_path: Path) -> None:
    (spec,) = load_sources(write_yaml(tmp_path, GUIDE_YAML))
    path = tmp_path / "양식.hwp"
    path.write_bytes(b"x")
    with pytest.raises(ValueError, match="PDF"):
        read_source(path, spec.sources[0])


@pytest.mark.parametrize(
    ("line", "is_heading"),
    [
        ("1. 신청자격", True),
        ("가. 소득기준", True),
        ("□ 자격 요건", True),
        ("12. 23.", False),  # 날짜 조각
        ("12. 28.(월) 2월~5월", False),  # 날짜로 시작
        ("11. 문의처 22", False),  # 목차 줄(쪽 번호로 끝남)
        ("3. (분양권등을 상속·증여 등의 사유로 처분)", False),  # 괄호로 시작하는 본문
        ("1. " + "가" * 60, False),  # 긴 본문 문장
    ],
)
def test_generic_notice_headings(line: str, is_heading: bool) -> None:
    rules = HEADING_PRESETS["generic_notice"]
    assert any(r.label(line) is not None for r in rules) is is_heading


def test_toc_line_is_dropped() -> None:
    assert TOC_LINE.match("12. 주택 위치 안내 ........... 33")
    assert not TOC_LINE.match("12. 주택 위치 안내")


def test_overlapping_space_inside_glyph_is_found() -> None:
    """SH PDF 실제 좌표 모양: "○" 뒤 공백 2개 중 둘째가 "입" 상자 안에서 시작한다 (chunk-v2)."""

    def ch(text: str, x0: float, x1: float, top: float = 177.8) -> dict:
        return {"text": text, "x0": x0, "x1": x1, "top": top}

    chars = [
        ch("○", 42.5, 52.3),
        ch(" ", 52.1, 54.8),  # 글자보다 먼저 시작: 진짜 띄어쓰기
        ch(" ", 54.8, 57.5),  # "입" 상자 안에서 시작: 빼야 한다
        ch("입", 54.6, 64.2, 177.9),
        ch("주", 64.0, 73.6, 177.9),
        ch(" ", 73.6, 76.3),  # 글자 사이 진짜 띄어쓰기
        ch("자", 76.3, 85.9, 177.9),
    ]
    assert overlapping_spaces(chars) == {(54.8, 177.8)}
