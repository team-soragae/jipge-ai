"""공고문 PDF 텍스트를 검색용 청크로 나눈다. (ai #53, 담당: 용현)

규칙
- 청크는 페이지를 넘지 않는다. 근거로 보여 줄 페이지(page)를 하나로 정하기 위해서다.
- 문서마다 제목 줄 규칙(HeadingRule)을 두고, 제목 줄을 만나면 청크를 끊는다.
  지금까지 만난 제목을 단계별로 이어 조항(clause)으로 남긴다. 예: "2. 신청 자격․요건 > □ 자격 요건"
- 조항은 페이지를 넘어 이어진다(다음 제목이 나올 때까지 같은 조항).
- 너무 짧은 조각(제목 줄만 있는 경우 등)은 다음 조각에 붙인다.
- 너무 긴 조각은 줄 단위로 max_chars 안쪽으로 자른다. 표(`|`로 칸을 나눈 줄) 중간에서
  잘리면 뒤 조각 맨 앞에 표 머리글 줄을 다시 붙인다. 숫자만 남은 행이 무슨 기준인지 알게 하려고.
- 쪽 번호가 없는 문서(웹페이지 md, hwpx)는 page를 None으로 둔다.

파일을 읽는 일은 하지 않는다. 입력은 (페이지 번호 또는 None, 텍스트) 목록이다.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

# 청크 규칙 버전. 규칙(제목 줄, 크기, 버리는 쪽)을 바꾸면 올린다. 모델 비교 파일은 버전별로 나뉜다
CHUNK_VERSION = "chunk-v1"
CLAUSE_MAX = 50  # policy_notice_chunks.clause가 VARCHAR(50)
LABEL_MAX = 24  # 조항 한 단계 이름의 최대 글자 수
DEFAULT_MAX_CHARS = 800
DEFAULT_MIN_CHARS = 80

# 쪽 번호만 있는 줄: "- 3 -", "27"
_PAGE_NUMBER = re.compile(r"^-?\s*\d{1,3}\s*-?$")
# PDF 글꼴의 장식 기호(사용자 정의 영역 U+E000~U+F8FF). 예: FAQ 분류 제목 앞의 U+F000
_PRIVATE_USE = re.compile("[\ue000-\uf8ff]")
# 제어문자. 일부 PDF에서 NUL(0x00)이 나오는데 PostgreSQL 텍스트에 넣을 수 없다
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 질문 첫 줄을 앞 청크에서 끌어오지 않는 경우: 앞 줄이 문장 끝으로 끝남
_SENTENCE_END = re.compile(r"[.?!)다요]$")


@dataclass(frozen=True)
class HeadingRule:
    """제목 줄 규칙.

    level: 0이 가장 큰 단계. 같거나 더 큰 단계 제목이 나오면 아래 단계 조항은 지운다.
    pattern: `label` 이름 그룹이 조항 이름이 된다(없으면 줄 전체).
    pull_previous_line: 제목 앞 줄을 새 청크로 가져온다. PDF 배치 때문에 질문 첫 줄이
        "Q1" 줄보다 위에 찍히는 FAQ용. 앞 줄이 문장 끝으로 끝나면(앞 답변의 끝) 가져오지 않는다.
    """

    level: int
    pattern: re.Pattern[str]
    pull_previous_line: bool = False

    def label(self, line: str) -> str | None:
        m = self.pattern.match(line)
        if m is None:
            return None
        text = m.groupdict().get("label") or line
        text = re.split(r"\s*:\s*", text.strip(), maxsplit=1)[0]  # "□ 사 업 명 : …" → "□ 사 업 명"
        return text[:LABEL_MAX].rstrip()


@dataclass(frozen=True)
class Chunk:
    page: int | None
    clause: str | None
    content: str


@dataclass
class _State:
    stack: dict[int, str] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    clause: str | None = None


def clean_lines(text: str, drop: Sequence[re.Pattern[str]] = ()) -> list[str]:
    """빈 줄, 쪽 번호 줄, 문서별로 버릴 줄을 뺀다."""
    out = []
    for raw in text.splitlines():
        line = _CONTROL.sub("", _PRIVATE_USE.sub("", raw)).strip()
        if not line or _PAGE_NUMBER.match(line):
            continue
        if any(p.match(line) for p in drop):
            continue
        out.append(line)
    return out


def _clause(stack: dict[int, str]) -> str | None:
    if not stack:
        return None
    return " > ".join(stack[k] for k in sorted(stack))[:CLAUSE_MAX].rstrip()


def _is_table_row(line: str) -> bool:
    return " | " in line


def _split_long(lines: list[str], max_chars: int) -> list[str]:
    pieces: list[str] = []
    buf: list[str] = []
    size = 0
    header: str | None = None  # 지금 지나는 표의 머리글 줄

    def cut() -> None:
        nonlocal buf, size
        pieces.append("\n".join(buf))
        buf, size = [], 0

    for line in lines:
        header = (header or line) if _is_table_row(line) else None
        while len(line) > max_chars:  # 한 줄이 너무 길면 글자 수로 자른다
            if buf:
                cut()
            pieces.append(line[:max_chars])
            line = line[max_chars:]
        if buf and size + len(line) + 1 > max_chars:
            cut()
            if header is not None and line != header:  # 표 중간에서 잘렸다
                buf, size = [header], len(header) + 1
        buf.append(line)
        size += len(line) + 1
    if buf:
        pieces.append("\n".join(buf))
    return pieces


def chunk_pages(
    pages: Iterable[tuple[int | None, str]],
    headings: Sequence[HeadingRule],
    *,
    drop: Sequence[re.Pattern[str]] = (),
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> list[Chunk]:
    """페이지 텍스트 목록을 청크 목록으로 바꾼다."""
    chunks: list[Chunk] = []
    st = _State()

    def flush(page: int | None, *, force: bool) -> None:
        text = "\n".join(st.lines)
        if not text or (not force and len(text) < min_chars):
            return  # 짧으면 다음 조각에 붙인다
        for piece in _split_long(st.lines, max_chars):
            chunks.append(Chunk(page=page, clause=st.clause, content=piece))
        st.lines = []

    for page, text in pages:
        for line in clean_lines(text, drop):
            rule, label = next(
                ((r, lb) for r in headings if (lb := r.label(line)) is not None), (None, None)
            )
            if rule is None or label is None:
                st.lines.append(line)
                continue
            carried: list[str] = []
            if rule.pull_previous_line and st.lines and not _SENTENCE_END.search(st.lines[-1]):
                carried = [st.lines.pop()]
            flush(page, force=False)
            st.stack = {k: v for k, v in st.stack.items() if k < rule.level}
            st.stack[rule.level] = label
            st.clause = _clause(st.stack)
            st.lines = [*st.lines, *carried, line]
        flush(page, force=True)  # 페이지 끝에서는 짧아도 끊는다(페이지를 넘지 않게)
    return chunks
