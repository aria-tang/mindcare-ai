"""文档解析（V2.3 §4.5：提取文本、表格及必要元数据）。

支持范围（开发期，ADR-023）：
  - `md` / `txt`：UTF-8 解码，单页文本；
  - `pdf`：pypdf 按页提取文本，保留真实页码；
  - 图片与扫描件暂不解析（明确失败，不做 OCR 猜测）。

解析失败统一抛 `DocumentParseError`，其 `code` 会被写入摄取任务，
不向普通日志写入文档正文。
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from pypdf import PdfReader

from mindcare.modules.knowledge.domain.chunking import ParsedPage

PARSER_VERSION = "parser-v1"
MAX_PAGES = 500
MIN_TEXT_LENGTH = 20

_TEXT_EXTENSIONS = {"md", "markdown", "txt"}
_SUPPORTED_MIME = {
    "text/markdown": "md",
    "text/plain": "txt",
    "text/x-markdown": "md",
    "application/pdf": "pdf",
}


class DocumentParseError(ValueError):
    """解析失败；`code` 为稳定错误码，便于任务重试与告警。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ParsedDocument:
    pages: list[ParsedPage]
    extension: str
    mime_type: str
    parser_version: str = PARSER_VERSION

    @property
    def text_length(self) -> int:
        return sum(len(page.text) for page in self.pages)


def _extension_of(filename: str, mime_type: str | None) -> str:
    name = (filename or "").strip().lower()
    if "." in name:
        extension = name.rsplit(".", 1)[1]
        if extension in _TEXT_EXTENSIONS or extension == "pdf":
            return "md" if extension == "markdown" else extension
    mime = (mime_type or "").split(";")[0].strip().lower()
    mapped = _SUPPORTED_MIME.get(mime)
    if mapped:
        return mapped
    raise DocumentParseError("unsupported_format", "仅支持 md / txt / pdf 文档")


def _decode_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentParseError("invalid_encoding", "文本文件必须为 UTF-8 编码") from exc


def _parse_pdf(data: bytes) -> list[ParsedPage]:
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - pypdf 的异常类型不稳定，统一归类
        raise DocumentParseError("pdf_unreadable", "PDF 无法解析") from exc
    if len(reader.pages) > MAX_PAGES:
        raise DocumentParseError("too_many_pages", f"PDF 页数超过上限 {MAX_PAGES}")
    pages: list[ParsedPage] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - 单页提取失败按空页处理，不影响其余页
            text = ""
        pages.append(ParsedPage(number=index, text=text.strip()))
    return pages


def parse_document(*, filename: str, mime_type: str | None, data: bytes) -> ParsedDocument:
    """解析文档；空内容/扫描件视为失败（不得伪造内容）。"""
    if not data:
        raise DocumentParseError("empty_file", "文件内容为空")
    extension = _extension_of(filename, mime_type)
    if extension == "pdf":
        pages = _parse_pdf(data)
        mime = "application/pdf"
    else:
        text = _decode_text(data)
        pages = [ParsedPage(number=1, text=text.strip())]
        mime = "text/markdown" if extension == "md" else "text/plain"

    parsed = ParsedDocument(pages=pages, extension=extension, mime_type=mime)
    if parsed.text_length < MIN_TEXT_LENGTH:
        code = "pdf_no_text" if extension == "pdf" else "empty_text"
        raise DocumentParseError(code, "未提取到可检索文本（扫描件/空白文档不进入索引）")
    return parsed
