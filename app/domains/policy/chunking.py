"""공고문 PDF 텍스트를 검색용 청크로 나눈다. (ai #53, 담당: 용현)

규칙
- 청크는 페이지를 넘지 않는다. 근거로 보여 줄 페이지(page)를 하나로 정하기 위해서다.
- 문서마다 제목 줄 규칙(HeadingRule)을 두고, 제목 줄을 만나면 청크를 끊는다.
  지금까지 만난 제목을 단계별로 이어 조항(clause)으로 남긴다. 예: "2. 신청 자격․요건 > □ 자격 요건"
- 조항은 페이지를 넘어 이어진다(다음 제목이 나올 때까지 같은 조항).
- 너무 짧은 조각(제목 줄만 있는 경우 등)은 다음 조각에 붙인다.
- 너무 긴 조각은 줄 단위로 max_chars 안쪽으로 자른다. 표(`|`로 칸을 나눈 줄) 중간에서
  잘리면 뒤 조각 맨 앞에 표 머리글 줄을 다시 붙인다. 숫자만 남은 행이 무슨 기준인지 알게 하려고.
  칸 안 글이 여러 줄인 행은 중간에서 자르지 않고 통째로 뒤 조각으로 넘긴다(chunk-v2).
- 쪽 번호가 없는 문서(웹페이지 md, hwpx)는 page를 None으로 둔다.

파일을 읽는 일은 하지 않는다. 입력은 (페이지 번호 또는 None, 텍스트) 목록이다.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

# 청크 규칙 버전. 규칙(제목 줄, 크기, 버리는 쪽)을 바꾸면 올린다. 모델 비교 파일은 버전별로 나뉜다
CHUNK_VERSION = "chunk-v2"  # v2: 표 행을 중간에서 자르지 않음, PDF 겹친 공백 제거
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


# 표 칸 안 글의 다음 줄. "1순위 | · 수급자 가구" 다음의 "· 한부모 가족", "(국민임대 기준)"
_CELL_CONTINUATION = re.compile(r"^[·(※]")


def _starts_row(line: str) -> bool:
    """표의 새 행이 시작하는 줄.

    칸 안 글의 다음 줄(`·`, `(`로 시작)은 `|`가 있어도 이어지는 줄이다.
    """
    return _is_table_row(line) and not _CELL_CONTINUATION.match(line)


def _last_index(buf: list[str], match) -> int | None:  # noqa: ANN001
    return next((i for i in range(len(buf) - 1, -1, -1) if match(buf[i])), None)


def _split_long(lines: list[str], max_chars: int) -> list[str]:
    """줄 단위로 max_chars 안쪽으로 자른다.

    표 안에서는 행 중간에서 자르지 않는다. 칸 안 글이 여러 줄이면("1순위 | · 수급자 가구" 다음
    "· 한부모 가족") 그 행을 통째로 다음 조각으로 넘기고, 다음 조각 앞에 표 머리글을 붙인다.
    넘길 곳 앞에 머리글 줄만 있으면(표가 막 시작했으면) 머리글째 다음 조각으로 넘긴다.
    """
    pieces: list[str] = []
    buf: list[str] = []
    size = 0
    header: str | None = None  # 지금 지나는 표의 머리글 줄

    def cut(keep_from: int | None) -> list[str]:
        """buf를 조각으로 내보내고, keep_from부터는 다음 조각으로 넘길 줄로 돌려준다."""
        nonlocal buf, size
        carry: list[str] = []
        if keep_from is not None and 0 < keep_from < len(buf):
            buf, carry = buf[:keep_from], buf[keep_from:]
        pieces.append("\n".join(buf))
        buf, size = [], 0
        return carry

    for line in lines:
        in_table = header is not None
        if _starts_row(line):
            header = header or line
        elif not (in_table and (_is_table_row(line) or _CELL_CONTINUATION.match(line))):
            header = None
        while len(line) > max_chars:  # 한 줄이 너무 길면 글자 수로 자른다
            if buf:
                cut(None)
            pieces.append(line[:max_chars])
            line = line[max_chars:]
        if buf and size + len(line) + 1 > max_chars:
            keep = None
            if header is not None:
                if not _starts_row(line):  # 행 중간이다: 그 행을 통째로 넘긴다
                    keep = _last_index(buf, _starts_row)
                # 넘길 곳 앞에 머리글 줄(2줄 이하)만 있으면 머리글째 넘긴다
                at = _last_index(buf, lambda x, h=header: x == h)
                boundary = len(buf) if keep is None else keep
                if at is not None and boundary - at <= 2:
                    keep = at
            carry = cut(keep)
            if header is not None and (carry[0] if carry else line) != header:
                carry = [header, *carry]  # 표 중간에서 잘렸다
            buf = carry
            size = sum(len(x) + 1 for x in buf)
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
