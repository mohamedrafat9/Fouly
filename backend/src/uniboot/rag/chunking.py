"""Deterministic text chunking.

Chunks are built from paragraphs and then split on character budget, with a
character overlap. The offsets are retained so a chunk can be located in the
original document.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

WHITESPACE_RE = re.compile(r"[ \t\u00a0]+")
HEADING_RE = re.compile(r"^\s*\(?\s*(?:مادة|الباب|الفصل)\s*\)?\s*[٠-٩0-9]")
TOC_TITLES = {"المحتوى", "الفهرس", "Table of Contents"}
TOC_LINE_RE = re.compile(r"^\s*\(?\s*(?:مادة|الباب|الفصل)\s*\)?\s*[٠-٩0-9].*[٠-٩0-9]\s*$")


def is_table_of_contents(text: str) -> bool:
    """A page that only lists section titles and page numbers.

    Indexing a table of contents makes "what are the graduation requirements"
    retrieve the TOC entry instead of the section itself, so these pages are
    kept in the source document but not vectorised.

    A course-description page also starts with the literal line "Contents";
    that is a field label, not a table of contents, so only an explicit TOC
    title or a dense run of numbered section lines counts.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    numbered = sum(1 for line in lines if TOC_LINE_RE.match(line))
    if numbered >= 8:
        return True
    return lines[0] in TOC_TITLES and len(lines) >= 8


def split_sections(text: str, initial_heading: str | None = None) -> list[tuple[str | None, str]]:
    """Split page text at article/section headings, carrying the heading forward.

    The heading line stays in the section text so a chunk still contains the
    words a student searches for, and the caller stores it separately for
    ranking and display.
    """
    heading = initial_heading
    buffer: list[str] = []
    sections: list[tuple[str | None, str]] = []
    for line in text.splitlines():
        if HEADING_RE.match(line):
            if buffer:
                sections.append((heading, "\n".join(buffer)))
            heading = line.strip()
            buffer = [line]
        else:
            buffer.append(line)
    if buffer:
        sections.append((heading, "\n".join(buffer)))
    return sections


def last_heading(text: str, initial_heading: str | None = None) -> str | None:
    heading = initial_heading
    for line in text.splitlines():
        if HEADING_RE.match(line):
            heading = line.strip()
    return heading


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    start: int
    end: int
    page_number: int | None = None
    heading: str | None = None

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def _normalize(text: str) -> str:
    return WHITESPACE_RE.sub(" ", text).strip()


def chunk_text(
    text: str,
    *,
    size: int = 1000,
    overlap: int = 150,
    page_number: int | None = None,
    heading: str | None = None,
) -> list[Chunk]:
    """Split `text` into overlapping chunks without cutting words when possible."""
    if size <= 0:
        raise ValueError("chunk size must be positive")
    if not 0 <= overlap < size:
        raise ValueError("chunk overlap must be in [0, size)")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    chunks: list[Chunk] = []
    index = 0
    cursor = 0
    length = len(normalized)

    while cursor < length:
        window_end = min(cursor + size, length)
        if window_end < length:
            # Prefer a paragraph or sentence boundary near the end of the window.
            search_start = max(cursor + size // 2, window_end - 200)
            boundary = max(
                normalized.rfind("\n\n", search_start, window_end),
                normalized.rfind(". ", search_start, window_end),
                normalized.rfind("\n", search_start, window_end),
            )
            if boundary > cursor:
                window_end = boundary + 1

        raw = normalized[cursor:window_end]
        cleaned = _normalize(raw)
        if cleaned:
            chunks.append(
                Chunk(
                    index=index,
                    text=cleaned,
                    start=cursor,
                    end=window_end,
                    page_number=page_number,
                    heading=heading,
                )
            )
            index += 1

        if window_end >= length:
            break
        next_cursor = window_end - overlap
        if next_cursor <= cursor:
            next_cursor = window_end
        cursor = next_cursor

    return chunks
