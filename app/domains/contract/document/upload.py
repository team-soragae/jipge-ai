"""업로드 파일 확인: 형식(PDF·JPG·PNG)과 크기(10MB). (ai #61, 담당: 화영)

형식은 화면이 보낸 content-type이 아니라 파일 앞부분(시그니처)으로 판단한다.
content-type은 확장자만 바꿔도 속일 수 있기 때문이다.
"""

from fastapi import UploadFile, status

from app.core.exceptions import JipgeError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB (REQ-039, D-24)

FILE_PDF = "pdf"
FILE_JPEG = "jpeg"
FILE_PNG = "png"

# 파일 형식별 시그니처(파일 맨 앞 바이트)
_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", FILE_PDF),
    (b"\xff\xd8\xff", FILE_JPEG),
    (b"\x89PNG\r\n\x1a\n", FILE_PNG),
)


class FileTooLargeError(JipgeError):
    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    code = "FILE_TOO_LARGE"
    message = "10MB 이하 파일만 올릴 수 있습니다."


class UnsupportedFileTypeError(JipgeError):
    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    code = "UNSUPPORTED_FILE_TYPE"
    message = "지원하지 않는 파일 형식입니다. PDF, JPG, PNG 파일을 올려주세요."


def detect_file_type(content: bytes) -> str | None:
    """시그니처로 파일 형식을 알아낸다. PDF·JPG·PNG가 아니면 None."""
    for signature, file_type in _SIGNATURES:
        if content.startswith(signature):
            return file_type
    return None


async def read_upload(file: UploadFile) -> tuple[bytes, str]:
    """업로드 파일을 읽어 (내용, 형식)을 돌려준다. 크기·형식이 맞지 않으면 예외.

    10MB를 넘는지 알 수 있도록 한도보다 1바이트 더 읽는다.
    우리 코드는 원본을 저장하지 않는다. 다만 Starlette는 요청을 받는 동안 업로드를
    임시 파일(SpooledTemporaryFile)에 둔다. 1MB 이하는 메모리에, 넘으면 디스크에 저장한다.
    여기서 닫으면(close) 바로 지워진다.
    """
    try:
        content = await file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    if len(content) > MAX_UPLOAD_BYTES:
        raise FileTooLargeError()
    file_type = detect_file_type(content)
    if file_type is None:
        raise UnsupportedFileTypeError()
    return content, file_type
