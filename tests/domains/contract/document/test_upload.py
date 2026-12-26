"""업로드 파일 형식·크기 확인 테스트."""

import io

import pytest
from starlette.datastructures import UploadFile

from app.domains.contract.document.upload import (
    MAX_UPLOAD_BYTES,
    FileTooLargeError,
    UnsupportedFileTypeError,
    detect_file_type,
    read_upload,
)

PDF = b"%PDF-1.7\n..."
JPEG = b"\xff\xd8\xff\xe0...."
PNG = b"\x89PNG\r\n\x1a\n...."


@pytest.mark.parametrize(
    ("content", "expected"),
    [(PDF, "pdf"), (JPEG, "jpeg"), (PNG, "png"), (b"GIF89a", None), (b"", None)],
)
def test_detect_file_type(content, expected):
    assert detect_file_type(content) == expected


def _upload(content: bytes, filename: str = "registry.pdf") -> UploadFile:
    return UploadFile(io.BytesIO(content), filename=filename)


@pytest.mark.anyio
async def test_read_upload_returns_content_and_type():
    content, file_type = await read_upload(_upload(PDF))

    assert content == PDF
    assert file_type == "pdf"


@pytest.mark.anyio
async def test_extension_does_not_decide_type():
    """확장자만 .pdf로 바꾼 파일은 받지 않는다."""
    with pytest.raises(UnsupportedFileTypeError):
        await read_upload(_upload(b"MZ\x90\x00", filename="virus.pdf"))


@pytest.mark.anyio
async def test_exactly_max_size_is_allowed():
    content = PDF + b"0" * (MAX_UPLOAD_BYTES - len(PDF))

    assert len((await read_upload(_upload(content)))[0]) == MAX_UPLOAD_BYTES


@pytest.mark.anyio
async def test_over_max_size_is_rejected():
    content = PDF + b"0" * (MAX_UPLOAD_BYTES - len(PDF) + 1)

    with pytest.raises(FileTooLargeError):
        await read_upload(_upload(content))
