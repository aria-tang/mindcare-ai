"""文件上传校验单元测试（白名单 pdf/md/jpg/png，前端 10MB / 后端 20MB）。"""

from __future__ import annotations

import pytest

from mindcare.modules.files.application.service import UploadRejected, validate_upload

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.7\n" + b"0" * 32
JPG = b"\xff\xd8\xff" + b"\x00" * 32
MD = "# 标题\n\n正文内容\n".encode()


def test_valid_types_accepted() -> None:
    assert validate_upload("a.png", "image/png", PNG) == "png"
    assert validate_upload("a.pdf", "application/pdf", PDF) == "pdf"
    assert validate_upload("a.jpg", "image/jpeg", JPG) == "jpg"
    assert validate_upload("a.md", "text/markdown", MD) == "md"


def test_extension_whitelist() -> None:
    with pytest.raises(UploadRejected, match="不支持的文件类型"):
        validate_upload("a.exe", "application/octet-stream", b"MZ\x00")
    with pytest.raises(UploadRejected):
        validate_upload("a.docx", None, b"PK\x03\x04")


def test_magic_number_mismatch_rejected() -> None:
    with pytest.raises(UploadRejected, match="魔数"):
        validate_upload("fake.png", "image/png", b"not-a-png")


def test_mime_mismatch_rejected() -> None:
    with pytest.raises(UploadRejected, match="类型与扩展名不符"):
        validate_upload("a.png", "application/pdf", PNG)


def test_markdown_must_be_utf8() -> None:
    with pytest.raises(UploadRejected, match="UTF-8"):
        validate_upload("a.md", "text/plain", b"\xff\xfe\x00\x00")


def test_size_limits() -> None:
    # 11MB（介于前端 10MB 与后端 20MB 之间）后端接受
    eleven_mb = b"%PDF-" + b"0" * (11 * 1024 * 1024)
    assert validate_upload("big.pdf", "application/pdf", eleven_mb) == "pdf"
    # 超过后端 20MB 上限拒绝
    too_big = b"%PDF-" + b"0" * (20 * 1024 * 1024)
    with pytest.raises(UploadRejected, match="上限"):
        validate_upload("huge.pdf", "application/pdf", too_big)


def test_empty_file_rejected() -> None:
    with pytest.raises(UploadRejected, match="必须大于 0"):
        validate_upload("empty.pdf", "application/pdf", b"")
