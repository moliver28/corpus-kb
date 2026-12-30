"""The index-reference hygiene pre-pass (AM-26, reference v2).

One pattern per rule, per-rule counts on the artifact. REF-H1 joins a
wrapped headword with its page-bearing flush-left next line; an
indented next line is a parent's sub-entry, so a real parent heading
never joins. REF-H2 strips the trailing comma glitch a page list
leaves. REF-H3 drops one-letter divider lines. REF-H4 drops footer
lines that carry a URL or the license banner.
"""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = [
    "MAX_HEADWORD_CHARS",
    "entry_from",
    "merge_wraps",
]

MAX_HEADWORD_CHARS = 80

#: Index entry lines carry page lists like ``12`` or ``7-9, 12, 20-22``.
#: The separator before the page list must consume a comma or a space, so
#: a headword like ``F1`` never glues its final digit into the page list.
_PAGE = r"\d{1,4}(?:\s*[-\u2013]\s*\d{1,4})?"
_ENTRY = re.compile(rf"^(?P<term>.+?)(?:,\s*|\s+)(?P<pages>{_PAGE}(?:,\s*{_PAGE})*)$")
_PAGES_ONLY = re.compile(rf"^(?P<pages>{_PAGE}(?:,\s*{_PAGE})*)$")
#: Running-header lines in both print shapes (REF-H5).
_PAGE_HEADER = re.compile(r"^(?:\d{1,4}\s+index|index\s+\d{1,4})$", re.IGNORECASE)
_CROSSREF = re.compile(
    r"^(?P<term>.+?)\s*[,;:]?\s+(?P<kind>see also|see)\b[.,:;\s]*(?P<target>.*)$",
    re.IGNORECASE,
)
#: Trailing comma/space glitch a page list leaves behind (REF-H2).
_REPAIR_TAIL = re.compile(r"[\s,]+$")
#: One-letter divider lines are structure, not content (REF3).
_DIVIDER_LINE = re.compile(r"^[A-Za-z]$")
#: Footer markers that are never index content (REF-H4).
_BOILERPLATE_MARKERS = ("http", "this content")


def entry_from(text: str) -> str | None:
    """The entry-ready form of one cleaned line, or None."""
    if _CROSSREF.match(text) is not None:
        return None
    if _ENTRY.match(text) is not None:
        return text
    return None


def merge_wraps(
    lines: list[str],
    hygiene: dict[str, int],
    validate: Callable[[str], bool] | None = None,
) -> list[str]:
    """Drop noise, repair tails, join wrapped headwords; count per rule.

    REF-H3 drops one-letter divider lines. REF-H4 drops footer lines
    that carry a URL or the license banner. REF-H5 drops running-header
    lines (``628 INDEX`` and ``INDEX 629``). REF-H2 strips the trailing
    comma glitch a page list leaves. REF-H1 joins a short page-less,
    crossref-free line with its page-bearing flush-left next line: that
    shape is a wrapped headword. An indented next line is a parent's
    sub-entry, so a real parent heading never joins. A term-bearing
    follow joins only when ``validate`` accepts the merged headword —
    the caller pins the book's own body text — while a pages-only
    follow is structurally unambiguous and joins without validation.
    """
    kept = _drop_noise(lines, hygiene)
    out: list[str] = []
    index = 0
    while index < len(kept):
        merged = _join_candidate(kept, index, hygiene, validate)
        if merged is not None:
            out.append(merged)
            index += 2
            continue
        out.append(_emit_line(kept[index], hygiene))
        index += 1
    return out


def _drop_noise(lines: list[str], hygiene: dict[str, int]) -> list[str]:
    """The REF-H3/H4/H5 drop pass; counts per rule."""
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        if _DIVIDER_LINE.match(stripped) is not None:
            hygiene["h3_dividers_dropped"] += 1
            continue
        if any(marker in stripped.casefold() for marker in _BOILERPLATE_MARKERS):
            hygiene["h4_boilerplate_dropped"] += 1
            continue
        if _PAGE_HEADER.match(stripped) is not None:
            hygiene["h5_page_headers_dropped"] += 1
            continue
        kept.append(line)
    return kept


def _emit_line(line: str, hygiene: dict[str, int]) -> str:
    """The emitted form of one unjoined line; counts the repair (H2)."""
    stripped = line.strip()
    cleaned = _REPAIR_TAIL.sub("", stripped)
    if cleaned != stripped:
        hygiene["h2_residue_repaired"] += 1
    lead = line[: len(line) - len(stripped)]
    return f"{lead}{cleaned}"


def _join_candidate(
    kept: list[str],
    index: int,
    hygiene: dict[str, int],
    validate: Callable[[str], bool] | None,
) -> str | None:
    """The merged line when REF-H1 joins at index, else None.

    The head line's repair counts here only when the join fires — the
    emit path never sees a joined head line.
    """
    stripped = kept[index].strip()
    cleaned = _REPAIR_TAIL.sub("", stripped)
    if not _joinable(cleaned):
        return None
    if index + 1 >= len(kept):
        return None
    follow_raw = kept[index + 1]
    follow_indent = len(follow_raw) - len(follow_raw.lstrip())
    follow_stripped = _REPAIR_TAIL.sub("", follow_raw.strip())
    follow_match = _ENTRY.match(follow_stripped)
    if follow_match is None or follow_indent >= 2:
        return None
    follow_term = follow_match.group("term").strip()
    pages_only = _PAGES_ONLY.match(follow_stripped) is not None
    if not pages_only and validate is not None and not validate(f"{cleaned} {follow_term}"):
        hygiene["h1_join_rejected"] += 1
        return None
    lead = kept[index][: len(kept[index]) - len(stripped)]
    merged = f"{lead}{cleaned} {follow_stripped}"
    if _ENTRY.match(merged.strip()) is None:
        return None
    if cleaned != stripped:
        hygiene["h2_residue_repaired"] += 1
    hygiene["h1_continuation_merged"] += 1
    return merged


def _joinable(cleaned: str) -> bool:
    """True when a line is a REF-H1 wrap candidate."""
    return bool(
        cleaned
        and len(cleaned) <= MAX_HEADWORD_CHARS
        and cleaned[-1] not in ".!?"
        and _CROSSREF.match(cleaned) is None
        and entry_from(cleaned) is None
    )
