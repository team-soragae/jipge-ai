"""합성 등기부 PDF 만들기. 실제 등기부는 저장소에 넣지 않는다. 이름·주소·번호는 모두 가짜다.

인터넷등기소 PDF의 모양을 흉내 낸다: 5칸 표, 띄어 쓴 제목("등 기 목 적"), 칸 안에서 잘리는 글자,
다음 장으로 이어지는 표, 맨 뒤의 "주요 등기사항 요약". 글꼴 파일 없이 PDF를 직접 쓴다.
"""

SIZE = 9
LINE = 12
LEFT, TOP, BOTTOM, WIDTH = 40, 800, 60, 510
RIGHTS_COLUMNS = (55, 95, 95, 85, 180)  # 순위번호·등기목적·접수·등기원인·권리자
RIGHTS_HEADER = ("순위번호", "등 기 목 적", "접 수", "등 기 원 인", "권리자 및 기타사항")
SUMMARY_HEADER = ("순위번호", "등기목적", "접수정보", "주요등기사항", "대상소유자")
OWNER_COLUMNS = (110, 100, 70, 160, 70)
OWNER_HEADER = ("등기명의인", "(주민)등록번호", "최종지분", "주 소", "순위번호")

Rows = list[tuple[str, ...]]


def _wrap(text: str, width: float) -> list[str]:
    """칸 너비에 맞춰 글자 단위로 자른다. 단어 중간에서도 잘린다."""
    limit = int((width - 6) // SIZE)
    lines = []
    for line in text.split("\n"):
        lines += [line[i : i + limit] for i in range(0, len(line), limit)] or [""]
    return lines


class FakeRegistry:
    """위에서 아래로 글과 표를 쓴다. 자리가 없으면 다음 장으로 넘어간다."""

    def __init__(self) -> None:
        self.pages: list[list[str]] = []
        self.new_page()

    def new_page(self) -> None:
        self.pages.append([])
        self.y = TOP

    def _draw(self, x: float, y: float, text: str) -> None:
        self.pages[-1].append(
            f"BT /F1 {SIZE} Tf {x} {y} Td <{text.encode('utf-16-be').hex()}> Tj ET"
        )

    def text(self, *lines: str) -> "FakeRegistry":
        for line in lines:
            if line:
                self._draw(LEFT, self.y - SIZE, line)
            self.y -= LINE + 4
        return self

    def _row(self, cells: tuple[str, ...], columns: tuple[int, ...]) -> None:
        wrapped = [_wrap(c, w) for c, w in zip(cells, columns, strict=True)]
        height = max(len(lines) for lines in wrapped) * LINE + 6
        if self.y - height < BOTTOM:
            self.new_page()
        x = LEFT
        for lines, width in zip(wrapped, columns, strict=True):
            self.pages[-1].append(f"{x} {self.y - height} {width} {height} re S")
            for index, line in enumerate(lines):
                if line:
                    self._draw(x + 3, self.y - 3 - SIZE - index * LINE, line)
            x += width
        self.y -= height

    def table(self, title: str, header: tuple, rows: Rows, columns: tuple) -> "FakeRegistry":
        if title:
            self._row((title,), (WIDTH,))
        self._row(header, columns)
        for row in rows:
            self._row(row, columns)
        self.y -= LINE
        return self

    def build(self) -> bytes:
        count = len(self.pages)
        kids = " ".join(f"{5 + i * 2} 0 R" for i in range(count))
        objects = [
            "<</Type/Catalog/Pages 2 0 R>>",
            f"<</Type/Pages/Kids[{kids}]/Count {count}>>",
            "<</Type/Font/Subtype/Type0/BaseFont/HYSMyeongJo-Medium/Encoding/UniKS-UCS2-H"
            "/DescendantFonts[4 0 R]>>",
            "<</Type/Font/Subtype/CIDFontType0/BaseFont/HYSMyeongJo-Medium/DW 1000"
            "/CIDSystemInfo<</Registry(Adobe)/Ordering(Korea1)/Supplement 1>>"
            "/FontDescriptor<</Type/FontDescriptor/FontName/HYSMyeongJo-Medium/Flags 6"
            "/FontBBox[0 -148 1001 880]/ItalicAngle 0/Ascent 880/Descent -148/StemV 93>>>>",
        ]
        for index, commands in enumerate(self.pages):
            body = "\n".join(commands)
            objects.append(
                "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>>>"
                f"/Contents {6 + index * 2} 0 R>>"
            )
            objects.append(f"<</Length {len(body)}>>stream\n{body}\nendstream")
        out, offsets = b"%PDF-1.7\n", []
        for number, item in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n{item}\nendobj\n".encode()
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\n".encode()
        return out + f"startxref\n{xref}\n%%EOF".encode()


OWNER_ROW = (
    "2",
    "소유권이전",
    "2019년5월20일\n제12345호",
    "2019년4월1일\n매매",
    "소유자 홍길동 800101-1******\n서울특별시 마포구 월드컵로 999",
)
FIRST_ROW = (
    "1",
    "소유권보존",
    "2005년3월2일\n제1111호",
    "",
    "소유자 합성건설주식회사 110111-0000000\n서울특별시 마포구 가상로 1",
)
MORTGAGE_ROW = (
    "1",
    "근저당권설정",
    "2021년3월2일\n제23456호",
    "2021년3월2일\n설정계약",
    "채권최고액 금240,000,000원\n채무자 홍길동\n서울특별시 마포구 월드컵로 999\n"
    "근저당권자 주식회사합성은행 110111-0000001\n서울특별시 중구 가상로 2\n(합성지점)",
)
OWNER_SUMMARY = (
    "홍길동 (소유자)",
    "800101-1******",
    "단독소유",
    "서울특별시 마포구 월드컵로 999",
    "2",
)
NONE = "- 기록사항 없음"


def summary_row(rank: str, purpose: str) -> tuple[str, ...]:
    """요약 2·3번 표의 한 줄."""
    return (rank, purpose, "2024년1월5일\n제77호", "합성 내용", "홍길동")


def build_registry(
    gapgu: Rows | None = None,
    eulgu: Rows | None = None,
    *,
    title: str = "등기사항전부증명서(말소사항 포함)",
    summary: bool = True,
    summary_owners: Rows | None = None,
    summary_gapgu: str | Rows = NONE,
    summary_eulgu: str | Rows = NONE,
    summary_on_new_page: bool = True,
    issued: str = "열람일시 : 2026년12월15일 08시25분00초",
) -> bytes:
    """집합건물 등기부 한 부. gapgu·eulgu는 표에 넣을 줄이고, eulgu가 None이면 을구 표가 없다.

    summary_gapgu·summary_eulgu: 요약에 적을 글자, 또는 표로 넣을 줄 목록(summary_row).
    """
    pdf = FakeRegistry()
    pdf.text(
        title,
        "- 집합건물 -",
        "고유번호 1144-2005-999999",
        "[집합건물] 서울특별시 마포구 서교동 999 합성아파트 제101동 제12층 제1203호",
    )
    pdf.table(
        "【 표 제 부 】 ( 1동의 건물의 표시 )",
        ("표시번호", "접 수", "소재지번,건물명칭 및 번호", "건 물 내 역", "등기원인 및 기타사항"),
        [("1", "2005년3월2일", "서울특별시 마포구 서교동 999", "철근콘크리트구조 15층 아파트", "")],
        RIGHTS_COLUMNS,
    )
    pdf.table(
        "【 표 제 부 】 ( 전유부분의 건물의 표시 )",
        ("표시번호", "접 수", "건 물 번 호", "건 물 내 역", "등기원인 및 기타사항"),
        [("1", "2005년3월2일", "제12층 제1203호", "철근콘크리트구조\n59.9㎡", "")],
        RIGHTS_COLUMNS,
    )
    rows = [FIRST_ROW, OWNER_ROW] if gapgu is None else gapgu
    pdf.table("【 갑 구 】 ( 소유권에 관한 사항 )", RIGHTS_HEADER, rows, RIGHTS_COLUMNS)
    if eulgu is not None:
        pdf.table(
            "【 을 구 】 ( 소유권 이외의 권리에 관한 사항 )", RIGHTS_HEADER, eulgu, RIGHTS_COLUMNS
        )
    pdf.text("-- 이 하 여 백 --", issued)
    if summary:
        if summary_on_new_page:
            pdf.new_page()
        pdf.text("주요 등기사항 요약 (참고용)", "1. 소유지분현황 ( 갑구 )")
        pdf.table("", OWNER_HEADER, summary_owners or [OWNER_SUMMARY], OWNER_COLUMNS)
        for heading, content in (
            ("2. 소유지분을 제외한 소유권에 관한 사항 ( 갑구 )", summary_gapgu),
            ("3. (근)저당권 및 전세권 등 ( 을구 )", summary_eulgu),
        ):
            if isinstance(content, str):
                pdf.text(heading, content)
            else:
                pdf.text(heading)
                pdf.table("", SUMMARY_HEADER, content, RIGHTS_COLUMNS)
        pdf.text("[ 참 고 사 항 ]")
    return pdf.build()
