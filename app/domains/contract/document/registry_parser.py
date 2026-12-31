"""등기부 글자·표에서 추출 항목 14개(fields[])를 만든다. (ai #60, 담당: 화영)

읽는 순서 (설계서 3·4절)
    1. 문서 확인    제목이 "등기사항전부증명서"가 아니면 등기부가 아니다(D-20)
    2. 기본 정보    발급일(열람일시), 고유번호, 주소
    3. 갑구·을구 표 순위번호별로 묶고, 등기목적으로 항목을 나눈다
    4. 말소         "3번근저당권설정등기말소"가 가리키는 등기를 뺀다(4.3절).
                    무엇을 말소했는지 하나로 정해지지 않으면 빼지 않고 알린다
    5. 요약 대조    마지막 장 "주요 등기사항 요약"으로 소유자를 읽고 3·4의 결과를 확인한다

가장 중요한 규칙: 못 읽은 것을 "해당 없음"으로 만들지 않는다.
"해당 없음"(빈 목록)은 그 구역을 끝까지 읽었을 때만 쓴다. 의심스러우면 "읽지 못함"(EMPTY)으로
두어 사용자가 원본을 보고 입력하게 한다.

등기부 표는 칸 안에서 단어가 잘려 줄이 바뀐다("근저당권설정등/기말소"). 제목은 글자 사이가
띄어져 있다("등 기 목 적"). 그래서 등기 단어는 빈칸을 모두 없애고 비교한다.
경고 문구(warnings)에는 이름을 넣지 않는다.

3·4의 표 읽기와 말소 처리는 registry_rights.py에 있다. 나머지는 모두 이 파일에서 한다.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from app.domains.contract.document.fields import (
    LIST_KEYS,
    SCALAR_KEYS,
    STATUS_EMPTY,
    STATUS_EXTRACTED,
)
from app.domains.contract.document.registry_pdf import Page, Table
from app.domains.contract.document.registry_rights import (
    DATE,
    EULGU,
    GAPGU,
    OTHER,
    RANK,
    REG_NO,
    TEXT_MAX_LENGTH,
    TITLE_PART,
    TRANSFER,
    Entry,
    Record,
    Section,
    clean_name,
    entry_value,
    first_date,
    has_rank_gap,
    holder_type_of,
    is_mixed,
    kinds_of,
    read_entries,
    read_sections,
    section_of,
    squash,
    to_date,
)

SOURCE_PDF_TEXT = "PDF_TEXT"

GAPGU_KEYS = (
    "owners",
    "provisionalSeizures",
    "seizures",
    "auctions",
    "trusts",
    "provisionalRegistrations",
)
EULGU_KEYS = ("mortgages", "jeonseRights", "leaseRegistrations")


class NotRegistryDocumentError(ValueError):
    """제목이 "등기사항전부증명서"가 아닌 문서(D-20)."""


class UnreadableRegistryError(ValueError):
    """글자가 없거나(스캔본) 필수 항목을 하나도 읽지 못한 문서(설계서 5절 전체 판독 실패)."""


@dataclass(frozen=True)
class Extraction:
    """추출 결과."""

    fields: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 주요 등기사항 요약
# ---------------------------------------------------------------------------

_SUMMARY_TITLE = "주요등기사항요약"


@dataclass(frozen=True)
class Summary:
    """마지막 장 요약. 말소되지 않은 등기만 적혀 있다.

    has_*: 등기가 있으면 True, "기록사항 없음"이면 False, 요약이 없거나 못 읽으면 None.
    rows: 구역별로 요약 표에 적힌 등기 (순위번호, 등기목적, 접수일).
    """

    owners: tuple[dict[str, Any], ...] = ()
    owner_ranks: frozenset[str] = frozenset()
    has_gapgu: bool | None = None
    has_eulgu: bool | None = None
    rows: dict[str, list[tuple[str, str, str | None]]] = field(default_factory=dict)


def _split_summary(pages: list[Page]) -> tuple[list[Page], list[Page]]:
    """본문과 요약을 나눈다. 보통 새 장으로 붙지만, 본문과 같은 장에 있어도 제목에서 나눈다."""
    for index, page in enumerate(pages):
        found = re.search(r"\s*".join(_SUMMARY_TITLE), page.text)
        if found is None:
            continue
        for number, table in enumerate(page.tables):
            title = re.search(r"\s*".join(_SUMMARY_TITLE), table.title)
            if title is None:
                continue
            before = Table(table.title[: title.start()], ())
            after = replace(table, title=table.title[title.start() :])
            body = Page(page.text[: found.start()], (*page.tables[:number], before))
            summary = Page(page.text[found.start() :], (after, *page.tables[number + 1 :]))
            return [*pages[:index], body], [summary, *pages[index + 1 :]]
    return pages, []


def _has_records(text: str, start: str, end: str) -> bool | None:
    match = re.search(rf"{start}(.*?)(?:{end}|$)", text)
    if match is None:
        return None
    return "기록사항없음" not in match.group(1)


def _read_summary(pages: list[Page]) -> Summary:
    text = squash("".join(page.text for page in pages))
    owners, owner_ranks = _summary_owners(pages)
    return Summary(
        owners=tuple(owners),
        owner_ranks=frozenset(owner_ranks),
        rows=_summary_rows(pages),
        has_gapgu=_has_records(text, r"2\.소유지분을제외한", r"3\.\(근\)저당권"),
        has_eulgu=_has_records(text, r"3\.\(근\)저당권및전세권등", r"\[참고사항\]"),
    )


def _summary_rows(pages: list[Page]) -> dict[str, list[tuple[str, str, str | None]]]:
    """2·3번 표: 순위번호 | 등기목적 | 접수정보 | 주요등기사항 | 대상소유자."""
    rows: dict[str, list[tuple[str, str, str | None]]] = {}
    section: str | None = None
    columns: list[int] | None = None
    for table in (table for page in pages for table in page.tables):
        title = squash(table.title)
        starts = {GAPGU: title.rfind("2.소유지분을제외한"), EULGU: title.rfind("3.(근)저당권")}
        last = max(starts, key=starts.get)
        if starts[last] >= 0:
            section, columns = last, None
        for row in table.rows:
            cells = [squash(cell) for cell in row]
            if "순위번호" in cells and "등기목적" in cells:
                received = next((i for i, c in enumerate(cells) if "접수" in c), -1)
                columns = [cells.index("순위번호"), cells.index("등기목적"), received]
                continue
            if section is None or columns is None or len(row) <= max(columns):
                continue
            rank = RANK.fullmatch(cells[columns[0]])
            if rank:
                received_at = first_date(row[columns[2]]) if columns[2] >= 0 else None
                rows.setdefault(section, []).append((rank.group(1), cells[columns[1]], received_at))
    return rows


def _summary_owners(pages: list[Page]) -> tuple[list[dict[str, Any]], set[str]]:
    """1. 소유지분현황 표: 등기명의인 | (주민)등록번호 | 최종지분 | 주소 | 순위번호."""
    owners: list[dict[str, Any]] = []
    ranks: set[str] = set()  # 지분을 여러 번 샀으면 한 칸에 "2, 5"처럼 적힌다
    columns: dict[str, int] | None = None
    for row in (row for page in pages for table in page.tables for row in table.rows):
        cells = [squash(cell) for cell in row]
        if "등기명의인" in cells and "순위번호" in cells:
            columns = {name: cells.index(name) for name in ("등기명의인", "순위번호")}
            columns["등록번호"] = next((i for i, c in enumerate(cells) if "등록번호" in c), -1)
            continue
        if columns is None or len(row) <= max(columns.values()):
            continue
        if "등기목적" in cells:
            columns = None  # 다음 표(2·3번)가 시작됐다
            continue
        # 순위번호가 없는 줄은 표 안내문이거나 윗줄에 이어진 주소다
        rank = RANK.match(cells[columns["순위번호"]])
        name = clean_name(re.sub(r"\([^()]*자\)\s*$", "", row[columns["등기명의인"]].strip()))
        if not rank or not name:
            continue
        ranks.update(re.findall(r"\d+", re.sub(r"\([^)]*\)", "", cells[columns["순위번호"]])))
        reg_no = row[columns["등록번호"]] if columns["등록번호"] >= 0 else None
        owners.append(
            {
                "rankNo": rank.group(1),
                "registeredAt": None,
                "holder": name,
                "holderType": holder_type_of(name, reg_no, "owners"),
            }
        )
    return owners, ranks


# ---------------------------------------------------------------------------
# 요약 대조
# ---------------------------------------------------------------------------


def _missing_rows(
    name: str, section: Section, rights: list[Entry], summary: Summary, warnings: list[str]
) -> list[Entry]:
    """요약에는 있는데 본문에서 찾지 못한 등기. 줄을 빠뜨렸거나 말소로 잘못 본 것이다.

    어느 쪽이 맞는지 알 수 없어 순위번호와 접수일만 채운다. 금액이 비어 있어 비율은 계산되지 않는다.
    """
    ranks = {record.rank for record in section.records}
    alive = {e.record.rank for e in rights}
    missing = []
    for rank, purpose, received_at in summary.rows.get(name, []):
        # 요약에는 변경·이전 부기등기("1-1 근저당권변경")도 나온다. 본문에 있으면 된다
        if rank in alive or ("-" in rank and rank in ranks):
            continue
        warnings.append(f"{name} {rank}번이 요약에는 있는데 본문에서 확인되지 않아요.")
        # 부기등기는 변경인지 새 등기인지 몰라 항목을 만들지 않는다
        for key in kinds_of(purpose) if "-" not in rank else []:
            value = entry_value(key, Record(rank, purpose, "", ""))
            entry = Entry(key, Record(rank, purpose, "", ""), value)
            entry.value["registeredAt"] = received_at
            missing.append(entry)
        if "-" in rank or not kinds_of(purpose):
            section.broken = True
    return missing


def _warn_extra(name: str, rights: list[Entry], summary: Summary, warnings: list[str]) -> None:
    """본문에는 유효한데 요약에는 없는 등기를 알린다. 빼지는 않는다."""
    listed = {rank.split("-")[0] for rank, _, _ in summary.rows.get(name, [])}
    # 안내용 등기(민간임대주택 등)는 요약에 없을 수 있어 비교하지 않는다. 따로 알린다
    for rank in dict.fromkeys(e.record.rank for e in rights if e.key != OTHER):
        if listed and rank.split("-")[0] not in listed:
            warnings.append(f"{name} {rank}번이 요약에는 없어요. 말소된 등기인지 확인해 주세요.")


# ---------------------------------------------------------------------------
# 소유자
# ---------------------------------------------------------------------------


def _owners(entries: list[Entry], summary: Summary, warnings: list[str]) -> list[dict[str, Any]]:
    """현재 소유자. 지분까지 계산된 요약 표를 먼저 쓰고, 없으면 마지막 소유권 이전을 쓴다."""
    transfers = [e for e in entries if e.key == "owners" and not e.cancelled]
    if summary.owners:
        if transfers and transfers[-1].record.main_rank not in summary.owner_ranks:
            warnings.append("소유자가 요약과 달라요. 등기부에서 현재 소유자를 확인해 주세요.")
        received = {e.record.rank: e.value["registeredAt"] for e in transfers}
        return [o | {"registeredAt": received.get(o["rankNo"])} for o in summary.owners]
    whole = [i for i, e in enumerate(transfers) if _is_whole_transfer(e.record.purpose)]
    if not whole:
        return []
    current = transfers[whole[-1] :]
    if len(current) > 1 or "공유자" in current[0].record.detail:
        warnings.append("소유자가 여러 명일 수 있어요. 등기부에서 소유자를 모두 확인해 주세요.")
    return [value for e in current for value in _owner_values(e)]


def _owner_values(entry: Entry) -> list[dict[str, Any]]:
    """소유자 한 줄의 소유자들. 공유자는 "지분 2분의 1 / 이름 번호"가 사람 수만큼 반복된다."""
    shared = re.findall(
        rf"지분\s*[\d.,]+\s*분의\s*[\d.,]+\s+([^\d]{{1,60}}?)\s*({REG_NO.pattern})",
        entry.record.detail,
    )
    if len(shared) < 2:
        return [entry.value]
    values = []
    for text, reg_no in shared:
        name = clean_name(text)
        holder_type = holder_type_of(name, reg_no, "owners")
        values.append(entry.value | {"holder": name, "holderType": holder_type})
    return values


def _is_whole_transfer(purpose: str) -> bool:
    pattern = rf"소유권보존|소유권{TRANSFER}|공유자전원지분전부이전"
    return re.search(pattern, purpose) is not None


# ---------------------------------------------------------------------------
# 기본 정보·표제부
# ---------------------------------------------------------------------------

_BUILDING_USES = (
    "다세대주택",
    "연립주택",
    "도시형생활주택",
    "다가구주택",
    "단독주택",
    "오피스텔",
    "아파트",
    "공동주택",
    "근린생활시설",
    "업무시설",
    "주택",
)


def _issued_date(pages: list[Page]) -> str | None:
    """발급일. 열람본은 "열람일시", 발급본은 발행일이나 증명 문구 옆의 날짜다."""
    text = "\n".join(page.text for page in pages)
    for pattern in (
        rf"(?:열람|발급|발행|출력)\s*일[시자]?\s*:?\s*{DATE}",
        rf"서\s*기\s*{DATE}",
        rf"{DATE}\s*법\s*원\s*행\s*정\s*처",
    ):
        for match in re.finditer(pattern, text):
            if issued := to_date(*match.groups()):
                return issued
    return None


def _join_wrapped(lines: Iterable[str]) -> str:
    """줄이 바뀐 주소를 한 줄로 잇는다. 단어 중간에서 잘렸으면 붙이고, 아니면 띄운다."""
    # 여러 줄을 합친 최종 문자열
    joined = ""
    for line in (part.strip() for part in lines):
        # 첫 번째 줄이거나 빈 줄이면 바로 연결
        if not joined or not line:
            joined += line
            continue
        # 새로운 단어가 시작되는지 확인
        starts_new_word = re.match(r"(?:제\s*\d|외\s*\d|\()", line)
        # 주소가 PDF에서 줄바꿈으로 잘린 경우 처리
        # "101" + "동 제12층", "123-" + "4", "서교" + "동 123"
        cut_number = re.search(r"[\d-]$", joined) and re.match(r"[\d-]|(?:동|층|호)(?:\s|$)", line)
        # 이전 줄이 완성된 단어인지 확인
        # 전 문자열이 숫자 또는 주소 관련 글자로 끝나는지 확인
        whole_word = re.search(r"(?:\d|[시도군구읍면동리로길층호가])$", joined)
        # 실제로 공백을 넣을지 결정
        # 새로운 단어가 시작되는 경우 또는
        # 이전 단어가 완성되어 있고, 숫자 등이 잘린 상황이 아닌 경우
        space = " " if starts_new_word or (whole_word and not cut_number) else ""
        joined += space + line
    return re.sub(r"\s+", " ", joined).strip()


def _address(text: str) -> tuple[str | None, str | None]:
    """첫 장의 "[집합건물] 주소". (부동산 종류, 주소)"""
    match = re.search(
        r"\[\s*(집합건물|건물|토지)\s*\]\s*(.+?)(?=\n\s*(?:【|고유번호|\[)|$)", text, re.DOTALL
    )
    if match is None:
        return None, None
    address = _join_wrapped(match.group(2).split("\n")[:3])
    return match.group(1), address[:TEXT_MAX_LENGTH] or None


def _title_part(pages: list[Page]) -> tuple[str | None, float | None]:
    """표제부의 (건물 용도, 전유부분 전용면적). 확인·표시용이라 못 읽으면 비워 둔다."""
    use, area, in_title, in_unit = None, None, False, False
    for table in (table for page in pages for table in page.tables):
        for is_title, row in ((True, (table.title,)), *((False, r) for r in table.rows)):
            text = squash("".join(row))
            section = section_of(text)
            if section is not None:
                in_title = section == TITLE_PART
                in_unit = in_title and "전유부분의건물의표시" in text
                continue
            if "대지권의" in text and "표시)" in text:
                in_title = in_unit = False  # 토지 면적이 적힌 표
            if is_title or not in_title or "표시번호" in text:
                continue
            if in_unit:
                areas = re.findall(r"(\d+(?:\.\d+)?)㎡", text)
                # 면적이 바뀌면 줄이 늘어난다. 마지막 줄이 현재 값이다
                if areas:
                    area = float(areas[0]) if len(areas) == 1 else None
            else:
                use = next((word for word in _BUILDING_USES if word in text), use)
    return use, area


# ---------------------------------------------------------------------------
# 합치기
# ---------------------------------------------------------------------------


def _is_cut_off(pages: list[Page], has_summary: bool) -> bool:
    """장이 빠졌거나 글자를 읽지 못한 장이 있는지."""
    if any(not page.text.strip() for page in pages):
        return True  # 스캔한 장이 섞여 있다
    # 장 아래쪽의 "1/4". 모든 장에서 번호가 맞을 때만 쪽수로 본다
    found = [
        re.search(rf"(?<!\d){number}\s*/\s*(\d+)\s*$", page.text.strip(), re.MULTILINE)
        for number, page in enumerate(pages, start=1)
    ]
    if all(found) and max(int(match.group(1)) for match in found) > len(pages):
        return True
    # 본문이 끝나면 "이 하 여 백"이 있고, 그 뒤에 요약이 붙는다. 둘 다 없으면 끝을 보지 못한 것이다
    return not has_summary and "이하여백" not in squash("".join(page.text for page in pages))


def _no_records_text(pages: list[Page], name: str) -> bool:
    """본문에 "【 을 구 】 … 기록사항 없음"이라고 적혀 있는지."""
    text = squash("".join(page.text for page in pages))
    return re.search(rf"【{name}】(?:\([^)]*\))?-*기록사항없음", text) is not None


def _is_complete(
    name: str, section: Section, body: list[Page], has_records: bool | None, check_gap: bool
) -> bool:
    """이 구역을 끝까지 읽었다고 믿을 수 있는지. 아니면 없는 항목을 "해당 없음"으로 쓰지 않는다."""
    if section.broken or is_mixed(section.records) or (check_gap and has_rank_gap(section.records)):
        return False
    if not section.records:
        # 등기가 하나도 없다. "기록사항 없음"이라고 적혀 있을 때만 믿는다
        written = section.no_records or _no_records_text(body, name)
        return has_records is False or (has_records is None and written)
    return True


def parse_registry(pages: list[Page]) -> Extraction:
    """읽은 페이지에서 추출 항목 14개를 만든다."""
    if not any(page.text.strip() for page in pages):
        raise UnreadableRegistryError()  # 스캔본. 글자가 없다
    title = squash(pages[0].text)
    if "등기사항전부증명서" not in title:
        raise NotRegistryDocumentError()

    # 본문과 마지막 요약 페이지 분리
    body, summary_pages = _split_summary(pages)
    # 요약 페이지에서 소유자와 권리 현황 추출
    summary = _read_summary(summary_pages) if summary_pages else Summary()
    warnings: list[str] = []
    values: dict[str, Any] = {}
    # 주소 추출
    kind, values["address"] = _address(pages[0].text)
    if kind == "토지":
        warnings.append("토지 등기부예요. 계약할 집의 건물 등기부인지 확인해 주세요.")
    if "별도등기" in squash("".join(page.text for page in body)):
        # 땅에 따로 잡힌 근저당 등은 건물 등기부에 나오지 않는다
        warnings.append("토지 별도등기 표시가 있어요. 토지 등기부도 확인해 주세요.")
    # 발급일 추출
    values["issuedDate"] = _issued_date(pages)
    unique_no = re.search(r"고유번호(\d{4}-\d{4}-\d{6})", title)
    values["uniqueNo"] = unique_no.group(1) if unique_no else None
    # 건물 용도와 전용면적 추출
    values["buildingUse"], values["exclusiveArea"] = _title_part(body)

    # 현재 유효사항본은 말소된 번호가 빠져 있어 번호가 비어도 정상이다
    check_gap = "현재유효사항" not in title[:200]
    cut_off = _is_cut_off(pages, bool(summary_pages))
    if cut_off:
        warnings.append("읽지 못한 장이 있어요. 등기부 전체가 들어 있는 파일인지 확인해 주세요.")
    elif not all(
        has is False or (has and summary.rows.get(name))
        for name, has in ((GAPGU, summary.has_gapgu), (EULGU, summary.has_eulgu))
    ):
        warnings.append("요약과 대조하지 못했어요. 읽은 내용을 원본과 비교해 주세요.")
    # 갑구·을구 표 구분
    sections = read_sections(body)
    for name, keys, has_records in (
        (GAPGU, GAPGU_KEYS, summary.has_gapgu),
        (EULGU, EULGU_KEYS, summary.has_eulgu),
    ):
        section = sections[name]
        # 등기목적 분석 및 말소·변경 반영
        entries = read_entries(section, warnings, name)
        alive = [e for e in entries if not e.cancelled]
        rights = [e for e in alive if e.key != "owners"]
        _warn_extra(name, rights, summary, warnings)
        missing = _missing_rows(name, section, rights, summary, warnings)
        if name == GAPGU and summary.owner_ranks - {r.main_rank for r in section.records}:
            section.broken = True  # 요약의 소유자 번호가 본문에 없다. 그 줄을 빠뜨린 것이다
        for entry in rights:
            if entry.key == OTHER:
                right = entry.value["name"]
                warnings.append(f"{name} {entry.record.rank}번 {right}: 분석하지 않는 등기예요.")
        # 갑구에는 소유자가 항상 있어 요약의 "기록사항 없음"이 등기가 없다는 뜻이 아니다
        complete = _is_complete(
            name, section, body, has_records if name == EULGU else None, check_gap
        )
        if cut_off or missing or (has_records and not rights):
            complete = False  # 빠진 장이 있거나, 요약에는 있는 등기를 표에서 찾지 못했다
        # 안내용 등기(민간임대주택 등)는 요약에 없을 수 있어 비교하지 않는다. 위에서 이미 알렸다
        if has_records is False and any(e.key != OTHER for e in rights):
            warnings.append(f"{name} 내용이 요약과 달라요. 말소된 등기인지 확인해 주세요.")
        if not complete:
            warnings.append(f"{name}를 다 읽지 못했어요. 빈 항목은 등기부를 보고 입력해 주세요.")
        for key in keys:
            if key != "owners":
                found = [e.value for e in rights + missing if e.key == key]
                values[key] = found or ([] if complete else None)
        if name == GAPGU:
            # 현재 소유자 판단
            values["owners"] = _owners(entries, summary, warnings) or None

    if not any(values[key] for key in ("issuedDate", "address", "owners")):
        raise UnreadableRegistryError()
    # 14개 항목과 상태값 생성
    fields = [
        {
            "key": key,
            "value": values[key],
            "source": SOURCE_PDF_TEXT,
            "status": STATUS_EMPTY if values[key] is None else STATUS_EXTRACTED,
        }
        for key in (*SCALAR_KEYS, *LIST_KEYS)
    ]
    return Extraction(fields=fields, warnings=warnings)
