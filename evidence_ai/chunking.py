from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

PAGE_RE = re.compile(r"<!--\s*pdf-page:\s*(\d+)\s*-->", re.IGNORECASE)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


@dataclass(frozen=True)
class ChunkDraft:
    ordinal: int
    section: str | None
    page_from: int
    page_to: int
    text: str
    token_count: int
    content_hash: str
    markdown_line_from: int
    markdown_line_to: int
    block_type: str


@dataclass(frozen=True)
class Paragraph:
    text: str
    page: int
    section: str | None
    markdown_line_from: int
    markdown_line_to: int
    block_type: str


def estimate_tokens(text: str) -> int:
    latin = re.findall(r"[A-Za-z0-9_]+", text)
    cjk = re.findall(r"[\u3400-\u9fff]", text)
    return len(latin) + len(cjk) + max(1, len(text) // 12)


def paragraphs_from_markdown(markdown: str) -> list[Paragraph]:
    page: int | None = None
    section: str | None = None
    buffer: list[str] = []
    buffer_start: int | None = None
    buffer_type = "text"
    paragraphs: list[Paragraph] = []

    def flush() -> None:
        nonlocal buffer, buffer_start, buffer_type
        text = "\n".join(buffer).strip()
        if text and page is not None:
            paragraphs.append(
                Paragraph(
                    text=text,
                    page=page,
                    section=section,
                    markdown_line_from=buffer_start or 1,
                    markdown_line_to=(buffer_start or 1) + len(buffer) - 1,
                    block_type=buffer_type,
                )
            )
        buffer = []
        buffer_start = None
        buffer_type = "text"

    for line_number, line in enumerate(markdown.splitlines(), start=1):
        marker = PAGE_RE.search(line)
        if marker:
            flush()
            page = int(marker.group(1))
            continue
        heading = HEADING_RE.match(line)
        if heading:
            flush()
            section = heading.group(2).strip()
            buffer.append(line)
            buffer_start = line_number
            buffer_type = "heading"
            continue
        if not line.strip():
            flush()
        else:
            if buffer_start is None:
                buffer_start = line_number
            if line.lstrip().startswith("!"):
                buffer_type = "image"
            elif "|" in line and buffer_type == "text":
                buffer_type = "table"
            buffer.append(line)
    flush()
    return paragraphs


def chunk_markdown(
    markdown: str, max_tokens: int = 480, overlap_tokens: int = 70
) -> list[ChunkDraft]:
    """Split by section and paragraph while retaining exact PDF page provenance."""
    paragraphs = paragraphs_from_markdown(markdown)
    chunks: list[ChunkDraft] = []
    current: list[Paragraph] = []
    current_tokens = 0

    def emit() -> None:
        nonlocal current, current_tokens
        if not current:
            return
        text = "\n\n".join(item.text for item in current).strip()
        chunks.append(
            ChunkDraft(
                ordinal=len(chunks),
                section=current[0].section,
                page_from=min(item.page for item in current),
                page_to=max(item.page for item in current),
                text=text,
                token_count=estimate_tokens(text),
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                markdown_line_from=min(item.markdown_line_from for item in current),
                markdown_line_to=max(item.markdown_line_to for item in current),
                block_type=(
                    current[0].block_type
                    if len({item.block_type for item in current}) == 1
                    else "mixed"
                ),
            )
        )
        overlap: list[Paragraph] = []
        overlap_size = 0
        if overlap_tokens > 0:
            for item in reversed(current):
                size = estimate_tokens(item.text)
                if overlap_size + size > overlap_tokens:
                    break
                overlap.insert(0, item)
                overlap_size += size
        current = overlap
        current_tokens = overlap_size

    for paragraph in paragraphs:
        size = estimate_tokens(paragraph.text)
        changed_section = current and paragraph.section != current[0].section
        too_many_pages = current and paragraph.page - current[0].page > 1
        if current and (
            changed_section or too_many_pages or current_tokens + size > max_tokens
        ):
            emit()
            if current and (
                paragraph.section != current[0].section
                or paragraph.page - current[0].page > 1
            ):
                current = []
                current_tokens = 0
        current.append(paragraph)
        current_tokens += size
    emit()
    return chunks
