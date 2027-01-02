"""적재할 공고·안내 문서 목록(sources.yaml)과 문서 읽기. (ai #52·#53, 담당: 용현)

문서를 추가할 때는 코드를 고치지 않고 sources.yaml에 몇 줄을 더한다.

- 공고(kind: NOTICE): SH·LH·서울시·국토부가 낸 모집 공고문. 원문 PDF는 사람이 받는다
  (SH·LH 사이트는 robots.txt로 봇 수집을 막는다).
- 안내(kind: GUIDE): 서울주거포털 정책 안내 페이지 본문(md). notice_id가 GUIDE_로 시작하고
  출처 문서명 앞에 "[포털 안내]"를 붙인다. 공고 목록(LIST_NOTICES)에는 나오지 않고
  근거 검색에만 쓴다.
  안내와 공고문 내용이 다르면 공고문이 우선이다.

읽을 수 있는 파일: PDF(쪽 번호 있음), md·hwpx(쪽 번호 없음). hwp(옛 한글 형식)는 읽지 않는다.
"""

import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import yaml

from app.domains.policy.chunking import HeadingRule
from app.domains.policy.models import GUIDE_NOTICE_PREFIX, NoticeProvider
from app.domains.policy.schemas import PolicyId

SOURCES_PATH = Path(__file__).with_name("sources.yaml")
GUIDE_PREFIX = GUIDE_NOTICE_PREFIX
GUIDE_TITLE_PREFIX = "[포털 안내] "
# 안내 문서(GUIDE) 출처 문서명 머리말. 모두 "[... 안내] "꼴이라 Agent가 공고문과 구분할 수 있다
GUIDE_TITLE_PREFIXES = {
    NoticeProvider.SEOUL.value: GUIDE_TITLE_PREFIX,  # 서울주거포털
    NoticeProvider.MOLIT.value: "[주택도시기금 안내] ",  # 주택도시기금 누리집 상품 안내
}
READABLE_SUFFIXES = (".pdf", ".md", ".hwpx")


class SourceKind(StrEnum):
    NOTICE = "NOTICE"
    GUIDE = "GUIDE"


# ---------------------------------------------------------------------------
# 제목 줄 규칙 묶음. sources.yaml에서 이름으로 고른다
# ---------------------------------------------------------------------------
MOLIT_CHAPTERS = (
    "추진 근거 및 체계|사업 개요|신청 및 접수|소득·재산 조사|지원 결정 및 통보"
    "|청년월세 지원금 지급|이의신청|사후관리"
)
HEADING_PRESETS: dict[str, tuple[HeadingRule, ...]] = {
    "seoul_notice": (
        HeadingRule(0, re.compile(r"^(?P<label>[1-9]\.\s+\S.*)$")),  # "2. 신청 자격․요건"
        HeadingRule(1, re.compile(r"^(?P<label>□\s*\S.*)$")),  # "□ 자격 요건"
    ),
    "seoul_faq": (
        HeadingRule(0, re.compile(r"^(?P<label>\S.*관련 Q&A)$")),  # "신청자격 관련 Q&A"
        HeadingRule(1, re.compile(r"^(?P<label>Q\d+)(\s|$)"), pull_previous_line=True),
    ),
    "molit_manual": (
        HeadingRule(0, re.compile(rf"^[1-6]\s+(?P<label>{MOLIT_CHAPTERS})(\s|$)")),
        HeadingRule(1, re.compile(r"^(?P<label>Q\d+)\s+\S")),  # "Q2 나이는 …"
        HeadingRule(1, re.compile(r"^(?P<label>[①-⑳]\s*\S.*)$")),  # "③ 주거비부담 요건"
    ),
    # 한국 공고문에 흔한 단계: "Ⅰ." → "1." → "가." → "□". 제목은 짧다(40자 이하).
    # 긴 줄은 번호가 붙은 본문 문장이라 제목으로 보지 않는다. "(" 로 시작하는 번호 줄도 본문이다.
    # 한글이 없는 줄("12. 23."), 날짜로 시작하는 줄("12. 28.(월)"), 쪽 번호로 끝나는
    # 목차 줄("11. 문의처 22")도 뺀다
    "generic_notice": tuple(
        HeadingRule(
            level,
            re.compile(
                rf"^(?=.*[가-힣])(?!.*\s\d{{1,3}}$)(?!\d{{1,2}}\.\s*\d{{1,2}}\.)(?P<label>{head}.{{0,38}})$"
            ),
        )
        for level, head in (
            (0, r"[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]\.?\s*[^\s(]"),
            (1, r"[1-9][0-9]?\.\s+[^\s(]"),
            (2, r"[가-하]\.\s+[^\s(]"),
            (3, r"□\s*[^\s(]"),
        )
    ),
    "markdown": (
        HeadingRule(0, re.compile(r"^#\s+(?P<label>\S.*)$")),
        HeadingRule(1, re.compile(r"^##\s+(?P<label>\S.*)$")),
        HeadingRule(2, re.compile(r"^###\s+(?P<label>\S.*)$")),
        HeadingRule(3, re.compile(r"^####\s+(?P<label>\S.*)$")),
    ),
}
# 목차 줄("12. 주택 위치 안내 ........ 33"). 제목으로 잡히면 뒤 쪽 청크의 조항이 틀어진다
TOC_LINE = re.compile(r".*(\.{4,}|·{4,}|…{2,}|-{6,})\s*\d*$")
DROP_PRESETS: dict[str, tuple[re.Pattern[str], ...]] = {
    "generic_notice": (TOC_LINE,),
    "molit_manual": (re.compile(r"^Q A$"), re.compile(r"^&$")),  # Q&A 쪽 머리 장식
    # 파일 맨 위의 출처·수집일 줄. 출처는 공고 url로 따로 보여 준다
    "markdown": (re.compile(r"^출처: "), re.compile(r"^수집일: ")),
}


@dataclass(frozen=True)
class SourceSpec:
    """공고 하나에 딸린 근거 문서 하나."""

    file: str  # 원본 폴더 기준 경로. 와일드카드(*) 가능. 예: "01_SH_청년매입임대/*.pdf"
    source_title: str
    headings: tuple[HeadingRule, ...]
    drop: tuple[re.Pattern[str], ...] = ()
    first_page: int | None = None  # PDF에서 넣을 첫 쪽(1부터). 목차·서식 쪽을 뺄 때 쓴다
    last_page: int | None = None
    # PDF 글자 간격 허용치. 기본(3)으로 띄어쓰기가 빠지는 PDF만 작게(예: 1.5) 준다
    x_tolerance: float | None = None


@dataclass(frozen=True)
class NoticeSpec:
    notice_id: str
    policy_id: str | None  # 판정 규칙이 없는 공고·안내는 None
    provider: str
    kind: SourceKind
    title: str
    notice_date: date
    apply_start: date | None
    apply_end: date | None
    url: str
    sources: tuple[SourceSpec, ...] = field(default=())
    district: str | None = None  # NULL이면 서울 전체(국토부는 전국)

    @property
    def notice_year(self) -> int:
        return self.notice_date.year


# ---------------------------------------------------------------------------
# sources.yaml 읽기
# ---------------------------------------------------------------------------
def _opt_date(value: Any) -> date | None:
    if value is None:
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _source(raw: dict[str, Any], guide_prefix: str | None) -> SourceSpec:
    preset = raw.get("headings", "markdown" if raw["file"].endswith(".md") else "generic_notice")
    if preset not in HEADING_PRESETS:
        raise ValueError(f"headings '{preset}'가 없다. 고를 수 있는 값: {sorted(HEADING_PRESETS)}")
    title = raw["source_title"]
    if guide_prefix and not title.startswith(guide_prefix):
        title = guide_prefix + title
    pages = raw.get("pages")
    return SourceSpec(
        file=raw["file"],
        source_title=title,
        headings=HEADING_PRESETS[preset],
        drop=DROP_PRESETS.get(raw.get("drop", preset), ()),
        first_page=pages[0] if pages else None,
        last_page=pages[1] if pages else None,
        x_tolerance=raw.get("x_tolerance"),
    )


def _notice(raw: dict[str, Any]) -> NoticeSpec:
    kind = SourceKind(raw.get("kind", SourceKind.NOTICE))
    notice_id = raw["notice_id"]
    if (kind == SourceKind.GUIDE) != notice_id.startswith(GUIDE_PREFIX):
        raise ValueError(f"{notice_id}: 안내(GUIDE)만 ID가 {GUIDE_PREFIX}로 시작한다")
    policy_id = raw.get("policy_id")
    if policy_id is not None:
        policy_id = PolicyId(policy_id).value
    provider = NoticeProvider(raw["provider"]).value
    guide_prefix = None
    if kind == SourceKind.GUIDE:
        if provider not in GUIDE_TITLE_PREFIXES:
            raise ValueError(
                f"{notice_id}: 안내 문서 제공처는 {sorted(GUIDE_TITLE_PREFIXES)} 중 하나"
            )
        guide_prefix = GUIDE_TITLE_PREFIXES[provider]
    return NoticeSpec(
        notice_id=notice_id,
        policy_id=policy_id,
        provider=provider,
        kind=kind,
        title=raw["title"],
        notice_date=_opt_date(raw["notice_date"]),  # type: ignore[arg-type]
        apply_start=_opt_date(raw.get("apply_start")),
        apply_end=_opt_date(raw.get("apply_end")),
        url=raw["url"],
        sources=tuple(_source(s, guide_prefix) for s in raw["sources"]),
        district=raw.get("district"),
    )


def load_sources(path: Path = SOURCES_PATH) -> tuple[NoticeSpec, ...]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    specs = tuple(_notice(n) for n in data["notices"])
    ids = [s.notice_id for s in specs]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"notice_id가 겹친다: {sorted(dup)}")
    return specs


# ---------------------------------------------------------------------------
# 문서 찾기·읽기 → (쪽 번호, 텍스트) 목록. 쪽이 없는 형식은 None
# ---------------------------------------------------------------------------
def find_file(source_dirs: list[Path], pattern: str) -> Path:
    """원본 폴더들에서 파일을 찾는다. 폴더 없이 파일 이름만 주면 하위 폴더까지 찾는다."""
    for base in source_dirs:
        hits = sorted(base.glob(pattern)) or (
            sorted(base.rglob(pattern)) if "/" not in pattern else []
        )
        hits = [h for h in hits if h.suffix.lower() in READABLE_SUFFIXES]
        if len(hits) > 1:
            names = ", ".join(h.name for h in hits)
            raise ValueError(f"'{pattern}'에 파일이 여러 개다({names}). 파일 이름까지 적는다")
        if hits:
            return hits[0]
    dirs = ", ".join(str(d) for d in source_dirs)
    raise FileNotFoundError(f"{dirs} 아래에 '{pattern}' 파일이 없다(읽는 형식: PDF·md·hwpx)")


def overlapping_spaces(chars: list[dict[str, Any]]) -> set[tuple[float, float]]:
    """같은 줄의 글자 상자 안에서 시작하는 공백 문자 위치(x0, top).

    일부 SH PDF는 글머리 기호 뒤 공백 2개가 첫 글자와 겹쳐 찍혀 있다(예: "○" 뒤 공백이
    "입" 상자 안에서 시작). 글자를 왼쪽부터 늘어놓으면 그 공백이 첫 글자 뒤로 들어가
    "○ 입 주자", "○ 연 령"이 된다. 글자보다 먼저 시작하는 공백은 진짜 띄어쓰기라 남긴다.
    """
    glyphs_by_line: dict[int, list[dict[str, Any]]] = {}
    for c in chars:
        if c["text"].strip():
            glyphs_by_line.setdefault(round(c["top"]), []).append(c)
    found = set()
    for c in chars:
        if c["text"] != " ":
            continue
        near = [g for t in (-1, 0, 1) for g in glyphs_by_line.get(round(c["top"]) + t, ())]
        if any(g["x0"] <= c["x0"] < g["x1"] - 0.5 for g in near):
            found.add((c["x0"], c["top"]))
    return found


def read_pdf(
    path: Path, first: int | None, last: int | None, x_tolerance: float | None = None
) -> list[tuple[int | None, str]]:
    import pdfplumber  # 배치에서만 쓰므로 여기서 불러온다

    def text(page) -> str:  # noqa: ANN001
        bad = overlapping_spaces(page.chars)
        if bad:
            page = page.filter(
                lambda o: not (o.get("object_type") == "char" and (o["x0"], o["top"]) in bad)
            )
        if x_tolerance is None:
            return page.extract_text() or ""
        # 간격을 좁히면 띄어쓰기가 살아나는 대신 공백이 겹쳐 나와 하나로 줄인다
        return re.sub(r" {2,}", " ", page.extract_text(x_tolerance=x_tolerance) or "")

    with pdfplumber.open(path) as pdf:
        first = first or 1
        last = min(last or len(pdf.pages), len(pdf.pages))
        return [(n, text(pdf.pages[n - 1])) for n in range(first, last + 1)]


def read_hwpx(path: Path) -> str:
    """hwpx(zip 안의 XML)에서 문단 글자를 꺼낸다. 표 안 문단은 따로 한 줄씩 나온다."""
    lines: list[str] = []
    with zipfile.ZipFile(path) as z:
        sections = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
        for name in sections:
            root = ElementTree.fromstring(z.read(name))
            parent = {child: p for p in root.iter() for child in p}
            for p in root.iter():
                if not p.tag.endswith("}p"):
                    continue
                texts = []
                for t in p.iter():
                    if not t.tag.endswith("}t") or not t.text:
                        continue
                    anc = parent.get(t)
                    while anc is not None and not anc.tag.endswith("}p"):
                        anc = parent.get(anc)
                    if anc is p:  # 표 안 문단은 그 문단에서 따로 센다
                        texts.append(t.text)
                line = "".join(texts).strip()
                if line:
                    lines.append(line)
    return "\n".join(lines)


def read_source(path: Path, src: SourceSpec) -> list[tuple[int | None, str]]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return read_pdf(path, src.first_page, src.last_page, src.x_tolerance)
    if suffix == ".md":
        return [(None, path.read_text(encoding="utf-8"))]
    if suffix == ".hwpx":
        return [(None, read_hwpx(path))]
    raise ValueError(f"{path.name}: 읽을 수 없는 형식이다. PDF로 받아 주세요")
