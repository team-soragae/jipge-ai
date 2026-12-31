"""등기부 추출: 원본 파일 → 추출값(fields[])과 경고. (ai #60, 담당: 화영)

글자가 들어 있는 PDF만 읽는다(registry_pdf.py → registry_parser.py).
사진(JPG·PNG)과 스캔 PDF는 OCR이 필요해 아직 읽지 못한다. 전체 판독 실패(OCR_FAILED)로 안내한다.
"""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

from app.domains.contract.document.registry_parser import (
    Extraction,
    UnreadableRegistryError,
    parse_registry,
)
from app.domains.contract.document.registry_pdf import read_pages
from app.domains.contract.document.upload import FILE_PDF

# 추출 제한 시간
EXTRACT_TIMEOUT_SEC = 60.0
# 동시에 읽는 등기부 수. PDF 읽기가 몰려도 서버의 다른 작업이 쓰는 스레드를 차지하지 않는다
# PDF 작업을 동시에 최대 2개까지 처리
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="registry-pdf")


def _read(content: bytes, deadline: float) -> Extraction:
    # PDF 원본 데이터를 읽어서 페이지별 텍스트 추출
    return parse_registry(read_pages(content, deadline))


async def extract_fields(content: bytes, file_type: str) -> Extraction:
    """원본 파일에서 등기부 추출값을 만든다. 돌려주는 fields 모양은 설계서 4.2절이다.

    content: 원본 파일 내용(메모리). 이 함수가 끝나면 호출한 쪽에서 버린다
    file_type: pdf / jpeg / png (upload.detect_file_type)
    등기부가 아니면 NotRegistryDocumentError, 읽지 못하면 그 밖의 예외를 낸다.

    비동기만으로는 동기식 PDF 읽기 작업이 이벤트 루프를 막을 수 있기 때문에,
    PDF 작업을 별도 스레드로 분리하고 async/await를 이용해 결과를 기다리는 구조
    """
    if file_type != FILE_PDF:
        # TODO: 외부 OCR(설계서 3.1절 [확인])이 정해지면 여기서 부른다
        raise UnreadableRegistryError()
    # PDF 읽기는 CPU를 오래 쓴다. 다른 요청이 멈추지 않게 별도 스레드에서 돌린다
    # 시간이 지나면 사용자에게는 바로 실패를 알리고, 스레드는 읽던 장까지만 읽고 멈춘다
    deadline = time.monotonic() + EXTRACT_TIMEOUT_SEC
    async with asyncio.timeout(EXTRACT_TIMEOUT_SEC):
        return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, _read, content, deadline)
