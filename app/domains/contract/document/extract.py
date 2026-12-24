"""등기부 추출. (ai #61, 담당: 화영)

지금은 OCR이 없어서 목업 추출값을 돌려준다. OCR(#60)이 들어오면 이 함수의 안쪽만 바꾼다.
돌려주는 모양은 설계서 4.2절 fields[]다.
"""

from typing import Any

from app.tools.mock_results import load_mock_result


async def extract_fields(content: bytes, file_type: str) -> list[dict[str, Any]]:
    """원본 파일에서 등기부 추출값(fields[])을 만든다.

    content: 원본 파일 내용(메모리). 이 함수가 끝나면 호출한 쪽에서 버린다
    file_type: pdf / jpeg / png (upload.detect_file_type)
    """
    # TODO(#60): PDF 텍스트(pdfplumber) → 부족하면 OCR로 보완(설계서 3절). 지금은 합성 목업 값
    del content, file_type
    return load_mock_result("contract_registry_document")["fields"]
