"""갑구·을구 표에서 유효한 권리를 읽는다. (ai #60, 담당: 화영)

순서: 표를 순위번호별로 묶기 → 등기목적으로 분류 → 말소·변경·회복 반영(설계서 4.3절) → 권리자·금액.
무엇을 말소했는지 하나로 정해지지 않으면 빼지 않고 알린다. 전체 합치기는 registry_parser.py가 한다.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.domains.contract.document.registry_pdf import Page, Row

TEXT_MAX_LENGTH = 200  # 확인 화면에서 저장할 수 있는 최대 길이(schemas._Text)

GAPGU, EULGU, TITLE_PART = "갑구", "을구", "표제부"


# ---------------------------------------------------------------------------
# 글자 다루기
# ---------------------------------------------------------------------------


def squash(text: str) -> str:
    """빈칸·줄바꿈을 모두 없앤다. 등기 단어를 비교할 때 쓴다."""
    return re.sub(r"\s+", "", text)


def to_date(year: str, month: str, day: str) -> str | None:
    """날짜가 올바른지 검사하고 YYYY-MM-DD 형식으로 변환"""
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


# 정규표현식을 이용해 한글 날짜 형식에서 연도, 월, 일을 추출하기 위한 패턴
DATE = r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"


def first_date(text: str) -> str | None:
    """문자열에서 가장 먼저 등장하는 날짜를 찾아 YYYY-MM-DD 형식으로 변환"""
    match = re.search(DATE, squash(text))
    return to_date(*match.groups()) if match else None


# ---------------------------------------------------------------------------
# 표 → 순위번호별 등기
# ---------------------------------------------------------------------------


@dataclass
class Record:
    """갑구·을구의 순위번호 하나. 표에서 여러 줄로 나뉜 내용을 합친 것이다."""

    rank: str
    purpose: str  # 등기목적 (빈칸 없음)
    received: str  # 접수 (날짜와 접수번호)
    detail: str  # 권리자 및 기타사항 (줄바꿈 유지)

    @property
    def main_rank(self) -> str:
        """주등기 번호 추출

        부기등기 "3-1"의 주등기 번호 "3"."""
        return re.match(r"\d+", self.rank).group()


@dataclass
class Section:
    """구역 하나. no_records: "기록사항 없음"이 적혀 있는지, broken: 줄을 빠뜨린 흔적이 있는지."""

    records: list[Record] = field(default_factory=list)
    no_records: bool = False
    broken: bool = False


RANK = re.compile(r"(\d+(?:-\d+)?(?:\(\d+\))?)(?:\(전[\d-]+\))?")
_SECTION_TITLES = (
    (EULGU, "소유권이외의권리에관한사항"),
    (GAPGU, "소유권에관한사항"),
    (TITLE_PART, "【표제부】"),
)
# 우리가 읽지 않는 표. 근저당 칸 안의 "공동담보목록 제2021-1호"와 헷갈리지 않게 첫머리만 본다
_OTHER_TITLE = re.compile(r"【(.+?)】|^\[?((?:공동담보|매매|전세)목록|목록번호)")


# 표로 읽히지 않고 표 밖에 남은 등기 내용. 표 머리("권리자 및 기타사항")는 뺀다
_LOOSE_RIGHT = re.compile(
    r"채권최고액|채권자|저당권|전세권|임차권|압류|가등기|경매개시|신탁원부|수탁자|소유권이전|"
    r"소유자|권리자(?!및기타)"
)


def section_of(text: str) -> str | None:
    """구역 제목이면 구역 이름, 다른 제목(공동담보목록 등)이면 그 제목, 제목이 아니면 None."""
    text = squash(text)
    for name, title in _SECTION_TITLES:
        if title in text:
            return name
    other = _OTHER_TITLE.search(text)
    return other.group() if other else None


def read_sections(pages: list[Page]) -> dict[str, Section]:
    """갑구·을구 표를 읽는다. 표가 다음 장으로 이어지면 앞 장의 구역을 그대로 쓴다."""
    sections = {GAPGU: Section(), EULGU: Section()}
    current: str | None = None
    for page in pages:
        for table in page.tables:
            before, current = current, section_of(table.title) or current
            if _LOOSE_RIGHT.search(squash(table.title)):
                # 테두리가 없는 줄 등 표로 잡히지 않은 등기가 있다. 앞뒤 구역 모두 믿지 않는다
                for name in {before, current} & sections.keys():
                    sections[name].broken = True
            for row in table.rows:
                title = section_of(" ".join(row))
                if title is not None:
                    current = title
                    continue
                if current in sections:
                    # 표의 여러 줄을 순위번호별로 묶기
                    _add_row(sections[current], row)
    return sections


def _add_row(section: Section, row: Row) -> None:
    """표 한 줄을 넣는다. 순위번호 칸이 비어 있으면 윗줄의 이어지는 내용이다."""
    if not any(cell.strip() for cell in row):
        return
    rank_text = squash(row[0])
    text = squash("".join(row))
    if "기록사항없음" in text:
        section.no_records = True
        return
    if rank_text == "순위번호" or "이하여백" in text:
        return
    if len(row) != 5:
        section.broken = True  # 칸이 다르게 잘렸다. 어느 칸인지 알 수 없어 버린다
        return
    _, purpose, received, _, detail = row
    if not rank_text:
        if not section.records:
            section.broken = True
            return
        last = section.records[-1]
        last.purpose += squash(purpose)
        last.received += received
        last.detail += "\n" + detail
        return
    match = RANK.fullmatch(rank_text)
    if match is None:
        section.broken = True
        return
    section.records.append(Record(match.group(1), squash(purpose), received, detail))


def is_mixed(records: list[Record]) -> bool:
    """순위번호는 뒤로 갈수록 커진다. 다시 작아지면 다른 구역의 줄이 섞인 것이다.

    부기등기("5-1")는 주등기 바로 뒤가 아닌 곳에 있어도 섞인 것으로 보지 않는다.
    """
    ranks = [int(record.main_rank) for record in records if "-" not in record.rank]
    return ranks != sorted(ranks)


def has_rank_gap(records: list[Record]) -> bool:
    """말소사항 포함본은 1번부터 빠짐없이 적힌다. 번호가 비면 줄을 빠뜨린 것이다."""
    ranks = {int(record.main_rank) for record in records}
    return bool(ranks) and ranks != set(range(1, max(ranks) + 1))


# ---------------------------------------------------------------------------
# 등기목적 → 항목
# ---------------------------------------------------------------------------

# "소유권이전청구권가등기", "소유권이전담보가등기"는 가등기다. 소유자가 바뀐 것이 아니다
TRANSFER = r"이전(?!청구권|담보)"
_KIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("provisionalSeizures", re.compile(r"가압류")),
    ("seizures", re.compile(r"(?<!가)압류")),
    ("auctions", re.compile(r"경매개시결정")),
    ("trusts", re.compile(r"신탁")),
    ("provisionalRegistrations", re.compile(r"가등기")),
    ("mortgages", re.compile(r"저당권")),
    ("jeonseRights", re.compile(r"전세권")),
    ("leaseRegistrations", re.compile(r"임차권")),
    ("owners", re.compile(rf"소유권보존|소유권(?:일부)?{TRANSFER}|지분(?:전부|일부)?이전")),
)
_TARGET = r"\d+(?:-\d+)?번(?:\(\d+\))?"
_TARGET_RANK = re.compile(r"(\d+(?:-\d+)?)번(\(\d+\))?")
# "3번근저당권설정등기말소", "1번근저당권설정,2번전세권설정등기말소". 일부말소·말소회복은 아니다
_CANCEL = re.compile(rf"{_TARGET}(?:(?!말소|회복).)*?(?<!일부)말소(?!회복|예고)")
_RESTORE = re.compile(rf"{_TARGET}(?:(?!회복).)*?회복")
# 이미 있는 등기를 고치거나 넘기는 부기등기. 새 권리가 아니다
_CHANGE = re.compile(
    rf"^{_TARGET}.*?(?:변경|경정|(?:저당권|전세권|임차권|가등기)(?:전부|일부)?이전|청구권(?:의)?이전)"
)
# 집 자체의 권리가 아니라 다른 권리에 딸린 것, 표시만 바꾼 것. 추출하지 않는다
# "1번근저당권담보추가"는 근저당이 하나 더 생긴 것이 아니다
_IGNORED = re.compile(
    rf"등기명의인|질권|전세권근저당|^{_TARGET}(?:근?저당권|전세권|임차권).*(?:압류|담보)"
)
# 분석 항목이 아니지만 사용자가 알아야 하는 등기
OTHER = "other"
_OTHER_RIGHTS = (
    "가처분",
    "예고등기",
    "환매특약",
    "지상권",
    "지역권",
    "금지사항",
    "공매공고",
    "민간임대주택",  # 등록임대주택 표시. 임대사업자의 집에 흔하다
    "거주의무",
)


def kinds_of(purpose: str) -> list[str]:
    """등기목적에 들어 있는 항목. "소유권이전신탁"처럼 두 가지가 같이 있을 수 있다."""
    if "공매공고" in purpose:
        return []  # "3번압류에의한공매공고". 압류가 하나 더 생긴 것이 아니다
    return [key for key, pattern in _KIND_PATTERNS if pattern.search(purpose)]


def _targets(segment: str) -> list[tuple[str, str]]:
    """말소·회복 문구가 가리키는 (순위번호, 그 번호 뒤의 등기 이름).

    "1번, 2번근저당권설정"처럼 이름이 뒤에 한 번만 나오면 앞 번호도 같은 이름으로 본다.
    """
    found = list(_TARGET_RANK.finditer(segment))
    ends = [m.start() for m in found[1:]] + [len(segment)] if found else []
    targets: list[tuple[str, str]] = []
    name = ""
    for match, end in reversed(list(zip(found, ends, strict=True))):
        rank = match.group(1) + (match.group(2) or "")
        text = segment[match.end() : end].strip(",및")
        if text in ("내지", "부터", "~") and targets and rank.isdigit() and targets[0][0].isdigit():
            # "1번내지3번"은 2번도 말소한 것이다
            targets[:0] = [(str(n), name) for n in range(int(rank) + 1, int(targets[0][0]))]
            text = ""
        name = text or name
        targets.insert(0, (rank, name))
    return targets


@dataclass
class Entry:
    """유효한지 따지는 등기 한 건."""

    key: str
    record: Record
    value: dict[str, Any]
    cancelled: bool = False


def _named(name: str) -> tuple[list[str], bool]:
    """말소 문구의 등기 이름을 (항목 목록, 이름이 적혀 있는지)로 바꾼다."""
    kinds = kinds_of(name) or [OTHER for word in _OTHER_RIGHTS if word in name][:1]
    return kinds, bool(kinds or re.sub(r"등기|말소|회복|된|의|,", "", name))


def _find_targets(entries: list[Entry], target: str, name: str) -> list[Entry]:
    """말소 문구가 가리키는 등기. 하나로 정해지지 않으면 빈 목록이다.

    주등기를 말소하면 부기등기도 같이 없어진다. 번호는 맞는데 이름이 다르면 다른 등기로 본다.
    """
    found = [e for e in entries if e.record.rank == target or e.record.main_rank == target]
    if not any(e.record.rank == target for e in found):
        return []  # 딱 맞는 번호가 없다. "1번"은 "1번(1)", "1번(2)" 중 어느 것인지 알 수 없다
    kinds, has_name = _named(name)
    if has_name:
        return [e for e in found if e.key in kinds]
    # "2번등기말소"처럼 번호만 있다. 그 번호의 등기가 하나일 때만 정해진다
    return found if len({e.key for e in found}) == 1 else []


def _cancel(
    entries: list[Entry],
    cancelled_by: dict[str, list[Entry]],
    record: Record,
    segment: str,
    purposes: dict[str, str],
) -> bool:
    """말소 문구를 반영한다. 무엇을 말소했는지 정해지지 않은 것이 있으면 False.

    purposes: 순위번호 → 등기목적. "1-1번등기말소"처럼 번호만 있으면 1-1번이 무엇이었는지 본다.
    """
    clear = True
    for target, name in _targets(segment):
        text = f"{target}번{name}" if _named(name)[1] else purposes.get(target, "")
        if _IGNORED.search(text):
            continue  # 근저당에 딸린 질권·가압류를 말소한 것이다. 근저당은 그대로 있다
        if _CHANGE.search(text):
            # "1번근저당권변경등기말소"는 변경만 되돌린 것이다. 근저당은 남고 금액은 알 수 없다
            for entry in entries:
                if entry.key == "mortgages" and entry.record.main_rank == target.split("-")[0]:
                    entry.value["maxClaimKrw"] = None
            clear = False
            continue
        found = _find_targets(entries, target, name)
        clear = clear and bool(found)
        for entry in found:
            # 말소 여부
            entry.cancelled = True
        cancelled_by.setdefault(record.rank, []).extend(found)
    return clear


def _restore(entries: list[Entry], cancelled_by: dict[str, list[Entry]], purpose: str) -> bool:
    """말소회복을 반영한다. 무엇이 되살아났는지 모르면 False.

    말소된 등기의 번호를 적기도 하고, 말소등기의 번호를 적기도 한다. 둘 다 찾는다.
    """
    clear = True
    for target, name in _targets(purpose):
        kinds, _ = _named(name)
        found = [e for e in cancelled_by.get(target, []) if not kinds or e.key in kinds]
        found = found or _find_targets(entries, target, name)
        clear = clear and bool(found)
        for entry in found:
            entry.cancelled = False
    return clear and _TARGET_RANK.search(purpose) is not None


def read_entries(section: Section, warnings: list[str], name: str) -> list[Entry]:
    """구역의 등기를 위에서부터 읽으며 말소·변경을 반영한다."""
    entries: list[Entry] = []
    cancelled_by: dict[str, list[Entry]] = {}  # 말소등기 번호 → 그때 말소한 등기
    ranks = {record.rank for record in section.records}
    ranks |= {record.main_rank for record in section.records}
    purposes = {record.rank: record.purpose for record in section.records}
    for record in section.records:
        purpose = re.sub(r"\([^)]*(?:이행|에기한)[^)]*\)", "", record.purpose)
        check = f"{name} {record.rank}번 말소 내용을 확인해 주세요."
        if ("말소" in purpose or "회복" in purpose) and any(
            target not in ranks for target, _ in _targets(purpose)
        ):
            section.broken = True  # 없는 번호를 가리킨다. 그 줄을 빠뜨린 것이다
        if "회복" in purpose:
            if not _restore(entries, cancelled_by, purpose):
                section.broken = True  # 되살아난 등기를 놓쳤을 수 있다
                warnings.append(check)
            continue
        # 말소. 지운 뒤 남는 글자가 이 순위번호의 새 등기다("소유권이전3번신탁등기말소")
        segments = _CANCEL.findall(purpose)
        if not all(
            [_cancel(entries, cancelled_by, record, segment, purposes) for segment in segments]
        ):
            warnings.append(check)
        purpose = _CANCEL.sub("", purpose)
        if "말소" in purpose:
            # 무엇을 말소했는지 모르거나 일부만 말소. 빼지 않고 알린다
            warnings.append(check)
            continue
        if not purpose or _IGNORED.search(purpose):
            continue
        if _CHANGE.search(purpose):
            _apply_change(entries, record, warnings, name)
            continue
        # 등기목적 분류
        kinds = kinds_of(purpose)
        for key in kinds:
            # 권리자와 날짜 등 추출
            entries.append(Entry(key, record, entry_value(key, record)))
        if not kinds:
            other = next((word for word in _OTHER_RIGHTS if word in purpose), None)
            if other:
                entries.append(Entry(OTHER, record, {"name": other}))
            else:
                section.broken = True  # 등기목적을 알아보지 못했다
                warnings.append(f"{name} {record.rank}번 등기를 읽지 못했어요.")
    return entries


def _apply_change(entries: list[Entry], record: Record, warnings: list[str], name: str) -> None:
    """변경·이전 부기등기를 주등기에 반영한다. 근저당 금액과 권리자는 바뀐 값이 유효하다."""
    target = _TARGET_RANK.match(record.purpose).group(1)
    is_owner_change = "소유권" in record.purpose or "지분" in record.purpose
    if not is_owner_change and not any(e.record.main_rank == target for e in entries):
        warnings.append(f"{name} {record.rank}번 변경 내용을 확인해 주세요.")
    for entry in entries:
        if entry.record.rank != target or entry.key not in kinds_of(record.purpose):
            continue
        new = entry_value(entry.key, record)
        if "채권최고액" in squash(record.detail):
            # 바뀐 금액을 읽지 못하면 None이다. 옛 금액으로 비율을 계산하지 않는다
            entry.value["maxClaimKrw"] = new["maxClaimKrw"]
        if re.search(r"(?<!일부)이전", record.purpose) and new.get("holder"):
            entry.value |= {"holder": new["holder"], "holderType": new["holderType"]}
    if is_owner_change:
        warnings.append(f"{name} {record.rank}번 소유권 변경 내용을 확인해 주세요.")


# ---------------------------------------------------------------------------
# 권리자·금액
# ---------------------------------------------------------------------------

_HOLDER_LABELS: dict[str, str] = {
    "owners": r"소유자|공유자|합유자|수탁자",
    "provisionalSeizures": r"채권자|권리자",
    "seizures": r"권리자|채권자",
    "auctions": r"채권자",
    "trusts": r"수탁자",
    "provisionalRegistrations": r"가등기권자|권리자",
    "mortgages": r"(?:근)?저당권자",
    "jeonseRights": r"전세권자",
    "leaseRegistrations": r"임차권자",
}
# 등록번호. 개인은 뒷자리가 가려져 있고(800101-1******) 법인은 다 보인다
# 번호 중간에서도 줄이 바뀐다("8001/01-1***/***")
REG_NO = re.compile(r"(?:\d\n?){6}\s*-\s*(?:[\d*]\n?){7}")
_SHARE = r"^지분\s*[\d.,]+\s*분의\s*[\d.,]+\s*"
_SIDO = (
    r"(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|제주|"
    r"충청|충북|충남|전라|전북|전남|경상|경북|경남)"
)
_CORPORATE = re.compile(
    r"주식회사|유한회사|합자회사|㈜|\(주\)|은행|금고|조합|공사|공단|재단|법인|신탁|캐피탈|보험|"
    r"보증|협회|교회|대부|저축|투자|카드|기금|세무서|^국$|대한민국|특별시|광역시|특별자치"
)


def holder_type_of(name: str, reg_no: str | None, key: str) -> str | None:
    """개인·법인 구분. 알 수 없으면 None이고, 마스킹할 때 개인으로 본다(설계서 11.2절)."""
    if reg_no and "*" in reg_no:
        return "PERSON"
    if _CORPORATE.search(squash(name)):
        return "CORPORATION"
    if key == "seizures" and re.search(r"[시군구]$", name):
        return "CORPORATION"  # 세금을 걷는 지방자치단체
    if re.fullmatch(r"[가-힣]{2,4}", name):
        return "PERSON"
    return None


def clean_name(text: str) -> str:
    """이름만 남긴다. 등록번호는 어디에도 저장하지 않으므로 여기서 확실히 지운다."""
    name = REG_NO.split(text)[0].replace("\n", "")
    name = re.split(rf"\s+(?={_SIDO}\S*\s)", name)[0]
    return re.sub(r"\s+", " ", re.sub(r"\d{6}\s*-.*", "", name)).strip(" ,")[:TEXT_MAX_LENGTH]


def _holder(key: str, detail: str) -> tuple[str | None, str | None]:
    """권리자 칸에서 (이름, 개인·법인)을 읽는다. 이름표("근저당권자") 뒤의 글자다."""
    # 줄 첫머리의 이름표만 본다. 마지막 것이 가장 나중에 적힌 내용이다
    labels = list(re.finditer(rf"(?m)^\s*(?:{_HOLDER_LABELS[key]})(?=\s)", detail))
    if not labels:
        return None, None
    rest = re.sub(_SHARE, "", detail[labels[-1].end() :].lstrip(), count=1)
    lines = rest.split("\n")
    # 이름이 길면 두세 줄로 나뉜다. 등록번호가 나오는 줄까지를 이름으로 본다
    for count in range(1, min(3, len(lines)) + 1):
        reg_no = REG_NO.search("\n".join(lines[:count]))
        if reg_no:
            name = clean_name("\n".join(lines[:count])[: reg_no.start()])
            return name or None, holder_type_of(name, reg_no.group(), key)
    name = clean_name(lines[0])
    return name or None, holder_type_of(name, None, key)


def _max_claim(detail: str) -> int | None:
    """채권최고액(원). 원화가 아니거나 읽지 못하면 None이고 보증금 비율은 확인 불가가 된다."""
    found = re.findall(r"채권(?:최고)?액금?([\d,]+)원", squash(detail))
    return int(found[-1].replace(",", "")) if found and found[-1].strip(",") else None


def entry_value(key: str, record: Record) -> dict[str, Any]:
    # 권리자와 권리 유형 추출
    holder, holder_type = _holder(key, record.detail)
    value = {
        "rankNo": record.rank,
        "registeredAt": first_date(record.received),
        "holder": holder,
        "holderType": holder_type,
    }
    if key == "mortgages":
        # 채권최고액 추출
        value["maxClaimKrw"] = _max_claim(record.detail)
    return value
