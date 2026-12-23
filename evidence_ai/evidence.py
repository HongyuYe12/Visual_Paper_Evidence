from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .retrieval import RetrievedChunk

CITATION_RE = re.compile(r"\[S(\d+)\]", re.IGNORECASE)
PAGE_RE = re.compile(r"<!--\s*pdf-page:\s*\d+\s*-->", re.IGNORECASE)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip().lower()


def source_text_matches(item: RetrievedChunk) -> bool:
    if not item.markdown_path:
        return True
    if item.markdown_line_from is None or item.markdown_line_to is None:
        return False
    path = Path(item.markdown_path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    start, end = item.markdown_line_from, item.markdown_line_to
    if start < 1 or end < start or end > len(lines):
        return False
    selected = "\n".join(lines[start - 1 : end])
    selected = PAGE_RE.sub("", selected)
    return _normalize(selected) == _normalize(item.text)


@dataclass(frozen=True)
class EvidenceCheck:
    accepted: bool
    cited_indexes: list[int]
    reason: str | None
    warnings: list[str]


def citation_indexes(answer: str) -> list[int]:
    return sorted({int(value) for value in CITATION_RE.findall(answer)})


def validate_answer_citations(
    answer: str, results: list[RetrievedChunk], *, require_citation: bool = True
) -> EvidenceCheck:
    indexes = citation_indexes(answer)
    if require_citation and not indexes:
        return EvidenceCheck(False, [], "回答没有包含有效的 [Sx] 引用。", [])
    invalid = [index for index in indexes if index < 1 or index > len(results)]
    if invalid:
        return EvidenceCheck(
            False, indexes, f"回答引用了不存在的证据编号：{invalid}。", []
        )
    warnings: list[str] = []
    for index in indexes:
        item = results[index - 1]
        if item.page_from < 1 or item.page_to < item.page_from:
            return EvidenceCheck(
                False, indexes, f"证据 S{index} 没有有效的 PDF 页码。", warnings
            )
        if (
            item.document_page_count is not None
            and item.page_to > item.document_page_count
        ):
            return EvidenceCheck(
                False,
                indexes,
                f"证据 S{index} 超出文档页数 {item.document_page_count}。",
                warnings,
            )
        if not item.text.strip():
            return EvidenceCheck(
                False, indexes, f"证据 S{index} 没有原文内容。", warnings
            )
        if (
            item.content_hash
            and hashlib.sha256(item.text.encode("utf-8")).hexdigest()
            != item.content_hash
        ):
            return EvidenceCheck(
                False, indexes, f"证据 S{index} 的内容哈希不一致。", warnings
            )
        if not source_text_matches(item):
            return EvidenceCheck(
                False, indexes, f"证据 S{index} 与 Markdown 原文行不一致。", warnings
            )
        if item.page_from != item.page_to:
            warnings.append(
                f"S{index} 跨越 PDF 第 {item.page_from}–{item.page_to} 页。"
            )
    return EvidenceCheck(True, indexes, None, warnings)
