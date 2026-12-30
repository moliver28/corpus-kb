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
from collections.abc import Callable
from dataclasses import dataclass, field

from corpus_kb.eval.textbook_index_freeze import (
    FORMAT_VERSION,
    IndexEntry,
    IndexReference,
)
from corpus_kb.eval.textbook_index_hygiene import (
    _CROSSREF,
    _ENTRY,
    _PAGES_ONLY,
    MAX_HEADWORD_CHARS,
    merge_wraps,
)
from corpus_kb.eval.textbook_keyterms_freeze import find_terms, term_matcher
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark

__all__ = [
    "FORMAT_VERSION",
    "IndexEntry",
    "IndexReference",
    "normalize_headword",
    "parse_index",
]

MAX_ENTRIES = 5000
MAX_CROSSREFS = 500
#: One page range expands to at most this many page numbers.
MAX_RANGE_PAGES = 50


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


def _entry_slot(
    merged: dict[tuple[str | None, str], _Slot],
    entry: re.Match[str],
    indent: int,
    pending_parent: str | None,
) -> tuple[_Slot | None, str | None]:
    """Merge one entry line into its slot; the pending parent chain.

    Returns the slot when the line merged, None when the entry cap
    already dropped this key, plus the updated pending parent.
    """
    term = entry.group("term").strip().rstrip(",;")
    key = normalize_headword(term)
    parent = pending_parent if indent >= 2 else None
    if indent < 2:
        pending_parent = None
    if len(merged) >= MAX_ENTRIES and (parent, key) not in merged:
        return None, pending_parent
    slot = merged.setdefault((parent, key), _Slot(key=key, parent=parent))
    if term not in slot.raws:
        slot.raws.append(term)
    slot.pages.update(_expand_pages(entry.group("pages")))
    return slot, pending_parent


def _index_start_page(bookmarks: list[OutlineBookmark]) -> int | None:
    """The 1-based page of the last ``Index`` outline bookmark, or None."""
    found = [mark.page for mark in bookmarks if mark.title.strip().casefold() == "index"]
    return found[-1] if found else None


def _body_validator(body_text: str) -> Callable[[str], bool]:
    """The corpus test for one merged headword (REF-H1 validation).

    The merged headword is accepted when the frozen matcher (AM-24b
    one-matcher law) finds it word-bounded in the book's own body text.
    Deterministic: the body comes from the same PDF the index pages
    come from, and the matcher is the vendored frozen one.
    """

    def accept(phrase: str) -> bool:
        matcher = term_matcher([normalize_headword(phrase)])
        return bool(find_terms(matcher, body_text))

    return accept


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
    # AM-33: collapse whitespace so a body occurrence that wraps a line
    # still validates a headword holding literal spaces. Text prep, not
    # a matcher change, so the one-matcher law holds.
    body_text = re.sub(r"\s+", " ", " ".join(page_texts[: max(start - 1, 0)]))
    validator = _body_validator(body_text) if body_text.strip() else None
    merged: dict[tuple[str | None, str], _Slot] = {}
    crossrefs: list[str] = []
    crossref_count = 0
    pending_parent: str | None = None
    last_slot: _Slot | None = None
    hygiene: dict[str, int] = {
        "h1_continuation_merged": 0,
        "h1_join_rejected": 0,
        "h2_residue_repaired": 0,
        "h3_dividers_dropped": 0,
        "h4_boilerplate_dropped": 0,
        "h5_page_headers_dropped": 0,
    }
    for line in merge_wraps(_index_lines(page_texts, start), hygiene, validator):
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
            slot, pending_parent = _entry_slot(merged, entry, indent, pending_parent)
            last_slot = slot or last_slot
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
        hygiene=hygiene,
    )
