"""등기부 PDF에서 글자와 표를 꺼낸다. (ai #60, 담당: 화영)

인터넷등기소 PDF에는 글자가 들어 있어 OCR 없이 읽는다(설계서 3.1절).
스캔 PDF는 글자가 없어 빈 문서로 나온다. 등기 내용 해석은 registry_parser.py가 한다.
등기부에는 개인정보가 많아 읽은 글자를 로그에 남기지 않는다(NFR-017).
"""

# PDF 파일의 바이트 데이터를 메모리에서 파일처럼 다루기 위해 사용
import io
import logging
import time
from dataclasses import dataclass

import pdfplumber

# 개인정보 보호를 위한 로그 설정
# pdfminer(pdfplumber가 쓰는 도구)는 DEBUG 로그에 PDF 내용을 남긴다. LOG_LEVEL=DEBUG여도 막는다
# 개인정보가 포함된 PDF 텍스트가 로그에 노출되지 않도록 방지
logging.getLogger("pdfminer").setLevel(logging.WARNING)

MAX_PAGES = 60  # 등기부는 보통 2~10장. 비정상적으로 긴 PDF가 서버를 오래 붙잡지 않게 한다

Row = tuple[str, ...]


class TooManyPagesError(ValueError):
    """MAX_PAGES를 넘는 PDF."""


@dataclass(frozen=True)
class Table:
    """표 하나. title은 표 바로 위에 있는 글자다(구역 제목이 표 밖에 있을 때 쓴다).

    장 맨 아래에 남은 글자는 rows가 빈 표로 넣는다. 구역 제목만 남고 표는 다음 장에 있을 수 있다.
    """

    title: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Page:
    text: str
    tables: tuple[Table, ...]


def read_pages(content: bytes, deadline: float | None = None) -> list[Page]:
    """PDF를 페이지별 글자와 표로 바꾼다. CPU를 쓰는 작업이라 별도 스레드에서 부른다.

    content: PDF 파일의 바이트 데이터
    deadline: 이 시각(time.monotonic)이 지나면 다음 장을 읽지 않고 TimeoutError로 끝낸다.
        스레드는 밖에서 멈출 수 없어 스스로 확인한다.
    """

    # PDF 파일의 바이트 데이터(content)를 메모리상의 파일 객체로 변환
    # 해당 데이터를 PDF로 열기
    # 실제 파일을 디스크에 저장하지 않고 메모리에서 처리하며, 작업이 끝나면 PDF 리소스 자동 정리
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise TooManyPagesError()
        pages = []
        # 모든 페이지를 하나씩 처리
        for page in pdf.pages:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError()
            # tables: 현재 페이지에서 발견한 표 목록
            # bottom: 직전에 처리한 표의 아래쪽 좌표(뒤에서 표와 표 사이의 글자를 분리하는 데 사용)
            # 이전에 발견한 표가 어디까지 내려와 있는지를 기억하는 변수
            # 즉, PDF 페이지를 위에서 아래로 읽으면서 이미 처리한 표의 끝 지점을 기억하는 기준점
            tables, bottom = [], 0.0
            # PDF에서 표의 위치와 구조 찾기
            # bbox: (왼쪽, 위, 오른쪽, 아래)
            # key=lambda t: t.bbox[1] => 표를 위에서 아래 순서로 정렬하여 읽는 순서대로 처리
            for table in sorted(page.find_tables(), key=lambda t: t.bbox[1]):
                top = table.bbox[1]
                # 직전 표의 아래쪽부터 현재 표의 위쪽까지 잘라 표 제목을 추출
                # 단, 첫 번째 표는 페이지 맨 위부터 현재 표의 시작점까지 잘라 제목을 추출
                above = page.crop((0, bottom, page.width, top)) if top > bottom else None
                # Table 객체 생성
                tables.append(
                    Table(
                        # 잘라낸 영역에서 일반 글자 추출
                        title=(above.extract_text() or "") if above else "",
                        # 표 안의 셀 데이터를 행과 열 구조로 추출하여 튜플로 변환
                        rows=tuple(
                            tuple(cell or "" for cell in row) for row in table.extract() or []
                        ),
                    )
                )
                # 표의 아래쪽 위치 기억
                # max()를 사용하여 표의 위치가 겹치거나 비정상적인 경우에도
                # 아래쪽 경계가 뒤로 이동하지 않도록 한다
                bottom = max(bottom, table.bbox[3])

            # 마지막 표 아래쪽에 남은 글자 처리
            if bottom < page.height:
                # 글자를 버리지 않고 별도의 Table 객체에 넣는다
                # rows=()이므로 실제 표 데이터는 없고 글자만 보관
                rest = page.crop((0, bottom, page.width, page.height)).extract_text() or ""
                tables.append(Table(title=rest, rows=()))
            # 페이지 전체 텍스트 추출
            pages.append(Page(text=page.extract_text() or "", tables=tuple(tables)))
            page.close()  # 페이지마다 쓴 메모리를 바로 비운다
        return pages
