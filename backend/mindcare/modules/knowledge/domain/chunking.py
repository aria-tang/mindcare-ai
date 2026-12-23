"""文档分块（V2.3 §4.5：分段并保留页码/段落来源）。

纯函数、可离线测试：
  - 先按空行切段落，再按句子边界装箱到目标长度；
  - 超长段落按句子/硬切拆分，保证单个 Chunk 不超过上限太多；
  - Chunk 保留 `page_from/page_to` 与最近的 Markdown 标题路径，
    便于引用定位到原始文档位置。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from mindcare.ai.embeddings import tokenize

DEFAULT_CHUNK_SIZE = 400
DEFAULT_CHUNK_OVERLAP = 60

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")


@dataclass(frozen=True)
class ParsedPage:
    """解析后的单页文本（Markdown/TXT 视为单页，PDF 按真实页码）。"""

    number: int
    text: str


@dataclass(frozen=True)
class ChunkDraft:
    chunk_index: int
    content: str
    page_from: int | None
    page_to: int | None
    section_path: str | None
    token_count: int

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _Block:
    text: str
    page: int
    section: str | None


def _heading_of(text: str) -> str | None:
    first_line = text.strip().splitlines()[0].strip() if text.strip() else ""
    matched = _HEADING.match(first_line)
    return matched.group(2).strip() if matched else None


def _blocks(pages: list[ParsedPage]) -> list[_Block]:
    blocks: list[_Block] = []
    for page in pages:
        section: str | None = None
        for raw in re.split(r"\n\s*\n", page.text or ""):
            text = raw.strip()
            if not text:
                continue
            heading = _heading_of(text)
            if heading:
                section = heading
            blocks.append(_Block(text=text, page=page.number, section=section))
    return blocks


def _split_long(text: str, limit: int) -> list[str]:
    """把超长段落按句子切成不超过 limit 的片段；单句过长时硬切。"""
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_SPLIT.split(text):
        if not sentence:
            continue
        candidate = f"{current}{sentence}"
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            pieces.append(current)
        if len(sentence) <= limit:
            current = sentence
            continue
        for start in range(0, len(sentence), limit):
            piece = sentence[start : start + limit]
            if len(piece) == limit:
                pieces.append(piece)
            else:
                current = piece
    if current:
        pieces.append(current)
    return pieces


def chunk_pages(
    pages: list[ParsedPage],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[ChunkDraft]:
    """把分页文本装箱为 Chunk；返回顺序即文档顺序。"""
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须为正数")
    overlap = max(0, min(overlap, chunk_size // 2))

    drafts: list[ChunkDraft] = []
    buffer: list[str] = []
    buffer_pages: list[int] = []
    buffer_sections: list[str | None] = []
    length = 0

    def flush() -> None:
        nonlocal buffer, buffer_pages, buffer_sections, length
        content = "\n\n".join(buffer).strip()
        if content:
            drafts.append(
                ChunkDraft(
                    chunk_index=len(drafts),
                    content=content,
                    page_from=min(buffer_pages) if buffer_pages else None,
                    page_to=max(buffer_pages) if buffer_pages else None,
                    section_path=buffer_sections[0] if buffer_sections else None,
                    token_count=len(tokenize(content)),
                )
            )
        buffer, buffer_pages, buffer_sections, length = [], [], [], 0

    for block in _blocks(pages):
        for piece in _split_long(block.text, chunk_size):
            separator = 2 if buffer else 0
            if length + separator + len(piece) > chunk_size and buffer:
                flush()
                if overlap:
                    tail = drafts[-1].content[-overlap:]
                    buffer = [tail]
                    buffer_pages = [drafts[-1].page_to or block.page]
                    buffer_sections = [block.section or drafts[-1].section_path]
                    length = len(tail)
            buffer.append(piece)
            buffer_pages.append(block.page)
            buffer_sections.append(block.section)
            length += separator + len(piece)
    flush()
    return drafts
