"""The back-of-book index parser (2026-12-27 scoreboard round).

``parse_index`` walks a golden book's outline, finds the ``Index``
bookmark, and parses the index pages into normalized headword entries.
The rulings that bind it: one normalized headword is one concept;
sub-entries are own concepts with their parent recorded; ``see`` and
``see also`` lines are not concepts and count as a separate class;
multi-page entries are one concept with the page span kept. The frozen
artifact (entries, counts, JSON round-trip) lives in
``textbook_index_freeze``; this module re-exports it so the parser
stays one import away.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from corpus_kb.eval.textbook_index_freeze import (
    FORMAT_VERSION,
    IndexEntry,
    IndexReference,
)
from corpus_kb.ingestion.strategies.textbook_pages import (
    OutlineBookmark,
    hush_pdf_logs,
    open_pdf,
    read_outline,
)

__all__ = [
    "FORMAT_VERSION",
    "IndexEntry",
    "IndexReference",
    "index_reference_from_pdf",
    "normalize_headword",
    "parse_index",
]

MAX_ENTRIES = 5000
MAX_CROSSREFS = 500
#: One page range expands to at most this many page numbers.
MAX_RANGE_PAGES = 50
MAX_HEADWORD_CHARS = 80
#: Index entry lines carry page lists like ``12`` or ``7-9, 12, 20-22``.
_PAGE = r"\d{1,4}(?:\s*[-\u2013]\s*\d{1,4})?"
_ENTRY = re.compile(rf"^(?P<term>.+?)\s*,?\s*(?P<pages>{_PAGE}(?:,\s*{_PAGE})*)$")
_PAGES_ONLY = re.compile(rf"^(?P<pages>{_PAGE}(?:,\s*{_PAGE})*)$")
_CROSSREF = re.compile(
    r"^(?P<term>.+?)\s*[,;:]?\s+(?P<kind>see also|see)\b[.,:;\s]*(?P<target>.*)$",
    re.IGNORECASE,
)


def normalize_headword(raw: str) -> str:
    """The concept key for one headword: NFKC, casefold, spaces collapsed.

    This is the exact normal form every scoreboard row uses: Unicode
    NFKC, then casefold, then runs of whitespace collapse to one space,
    then strip.
    """
    folded = unicodedata.normalize("NFKC", raw).casefold()
    return " ".join(folded.split())


def _expand_pages(page_part: str) -> tuple[int, ...]:
    """Page numbers from one page list; ranges expand, capped."""
    pages: list[int] = []
    for token in page_part.split(","):
        token = token.strip()
        if not token:
            continue
        head, sep, tail = token.partition("-")
        if sep and head.strip().isdigit() and tail.strip().isdigit():
            start, end = int(head), int(tail)
            if end >= start and end - start + 1 <= MAX_RANGE_PAGES:
                pages.extend(range(start, end + 1))
                continue
        if token.isdigit():
            pages.append(int(token))
    return tuple(sorted(set(pages)))


@dataclass
class _Slot:
    """One merged concept key under construction."""

    key: str
    parent: str | None
    raws: list[str] = field(default_factory=list)
    pages: set[int] = field(default_factory=set)


def _index_start_page(bookmarks: list[OutlineBookmark]) -> int | None:
    """The 1-based page of the last ``Index`` outline bookmark, or None."""
    found = [mark.page for mark in bookmarks if mark.title.strip().casefold() == "index"]
    return found[-1] if found else None


def _index_lines(page_texts: list[str], start_page: int) -> list[str]:
    """The index page texts as stripped lines; headers and page noise drop."""
    lines: list[str] = []
    for text in page_texts[max(start_page - 1, 0) :]:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.casefold() == "index" or stripped.isdigit():
                continue
            lines.append(line)
    return lines


def parse_index(
    bookmarks: list[OutlineBookmark], page_texts: list[str], book_digest: str
) -> IndexReference | None:
    """Parse the index pages; None when the book has no Index bookmark.

    Line shapes, in check order: a ``see``/``see also`` line is a cross
    reference; a bare page list continues the previous entry; a line
    ending in page numbers is an entry; a short line without pages is a
    parent headword, and an indented entry after it becomes its
    sub-entry. Everything else is noise. Entries merge on the
    normalized key under their parent chain, capped at MAX_ENTRIES;
    cross references are excluded and counted, capped at MAX_CROSSREFS.
    """
    start = _index_start_page(bookmarks)
    if start is None:
        return None
    merged: dict[tuple[str | None, str], _Slot] = {}
    crossrefs: list[str] = []
    crossref_count = 0
    pending_parent: str | None = None
    last_slot: _Slot | None = None
    for line in _index_lines(page_texts, start):
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if len(stripped) > 120:
            continue
        crossref = _CROSSREF.match(stripped)
        if crossref is not None:
            crossref_count += 1
            if len(crossrefs) < MAX_CROSSREFS:
                crossrefs.append(stripped)
            continue
        pages_only = _PAGES_ONLY.match(stripped)
        if pages_only is not None:
            if last_slot is not None:
                last_slot.pages.update(_expand_pages(pages_only.group("pages")))
            continue
        entry = _ENTRY.match(stripped)
        if entry is not None:
            term = entry.group("term").strip().rstrip(",;")
            key = normalize_headword(term)
            parent = pending_parent if indent >= 2 else None
            if indent < 2:
                pending_parent = None
            if len(merged) >= MAX_ENTRIES and (parent, key) not in merged:
                continue
            slot = merged.setdefault((parent, key), _Slot(key=key, parent=parent))
            if term not in slot.raws:
                slot.raws.append(term)
            slot.pages.update(_expand_pages(entry.group("pages")))
            last_slot = slot
            continue
        if len(stripped) <= MAX_HEADWORD_CHARS and stripped[-1] not in ".!?":
            key = normalize_headword(stripped)
            if len(merged) < MAX_ENTRIES and (None, key) not in merged:
                slot = _Slot(key=key, parent=None, raws=[stripped])
                merged[(None, key)] = slot
                last_slot = slot
            pending_parent = key
    entries = tuple(
        IndexEntry(
            key=slot.key,
            raws=tuple(slot.raws),
            pages=tuple(sorted(slot.pages)),
            parent=slot.parent,
        )
        for (_parent, _key), slot in sorted(
            merged.items(), key=lambda item: (item[0][0] or "", item[0][1])
        )
    )
    return IndexReference(
        format_version=FORMAT_VERSION,
        book_digest=book_digest,
        entries=entries,
        crossref_count=crossref_count,
        crossrefs=tuple(crossrefs),
    )


def index_reference_from_pdf(path: Path) -> IndexReference | None:
    """Open one PDF, read only the index pages, and parse them.

    Returns None when the file does not open or has no Index bookmark.
    The digest pins the bytes the parse came from.
    """
    from corpus_kb.ingestion.strategies.textbook_cache import file_sha256

    reader: Any | None
    reader, _note = open_pdf(path)
    if reader is None:
        return None
    try:
        bookmarks = read_outline(reader)
        start = _index_start_page(bookmarks)
        if start is None:
            return None
        with hush_pdf_logs():
            texts = [
                (reader.pages[index].extract_text() or "")
                for index in range(max(start - 1, 0), len(reader.pages))
            ]
    finally:
        reader.close()
    return parse_index(bookmarks, texts, file_sha256(path))
