"""The frame-qualified concept-recall row (AM-1104, Ruling 2).

Compares the parsed back-of-book index reference against the concept
universe. The universe is a sample frame, not ground truth, so the row
carries the frame label; the matchability audit rides along (crossrefs,
symbol headwords, normalization collisions, the unmatched list with a
cause class per entry) and the page-span summary (Ruling 2). Pure and
deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from corpus_kb.eval.textbook_index_reference import IndexReference
from corpus_kb.eval.textbook_saturation_frame import UniverseRow, is_symbol

__all__ = ["FRAME_LABEL", "miss_cause", "reference_recall"]

#: The frame-qualified recall label (gate finding AM-1104).
FRAME_LABEL = "index+KeyTerms frame recall"
#: Index divider keys that are structure, not concepts (AM-28).
_DIVIDER_KEYS = frozenset({"index"})
#: Boilerplate markers for footer lines the index parse must not carry.
_BOILERPLATE_MARKERS = ("http", "this content")


def miss_cause(key: str) -> str:
    """One deterministic cause class for an unmatched or junk term.

    The classes mirror the miss audit (AM-28): divider letters and the
    word index, footer boilerplate, trailing page-ref residue, the three
    bold-path junk shapes, and the unharvested default.
    """
    if len(key) == 1 or key in _DIVIDER_KEYS:
        return "divider"
    if any(marker in key for marker in _BOILERPLATE_MARKERS):
        return "boilerplate"
    if key.endswith(",") or re.search(r"[,\s]*\d[\d,\s]*$", key):
        return "page_ref_residue"
    if key.startswith(("a ", "an ", "the ")):
        return "article"
    if key[0].isdigit():
        return "digit"
    if re.match(r"[a-z]\.", key):
        return "letter_dot"
    return "unharvested"


def _cause_counts(unmatched: list[str]) -> dict[str, int]:
    """Per-class miss counts, sorted by class name (AM-28)."""
    counts: dict[str, int] = {}
    for key in unmatched:
        klass = miss_cause(key)
        counts[klass] = counts.get(klass, 0) + 1
    return {name: counts[name] for name in sorted(counts)}


def _page_span_row(spans: list[int]) -> dict[str, Any]:
    """The page-span summary (Ruling 2)."""
    return {
        "multi_page_entries": sum(1 for span in spans if span > 1),
        "max": max(spans, default=0),
        "mean": round(sum(spans) / len(spans), 3) if spans else None,
    }


def reference_recall(
    universe: Mapping[str, UniverseRow], reference: IndexReference
) -> dict[str, Any]:
    """The frame-qualified recall row over the parsed index reference."""
    found = {
        key for key, row in universe.items() if "key_terms" in row.sources or "graph" in row.sources
    }
    entries = reference.entries
    spans = [entry.page_span for entry in entries]
    symbols = sum(1 for entry in entries if is_symbol(entry.key))
    collision_extras = sum(len(set(entry.raws)) - 1 for entry in entries)
    matchable = len(entries) - symbols - collision_extras
    matched = sum(1 for entry in entries if not is_symbol(entry.key) and entry.key in found)
    unmatched = sorted(
        entry.key for entry in entries if not is_symbol(entry.key) and entry.key not in found
    )
    return {
        "label": FRAME_LABEL,
        "value": round(matched / matchable, 6) if matchable else None,
        "index_entries": len(entries),
        "matchable_entries": matchable,
        "matched": matched,
        "unmatched_causes": {
            "crossrefs": reference.crossref_count,
            "symbol_headwords": symbols,
            "normalization_collisions": collision_extras,
        },
        "unmatched_list": unmatched,
        "unmatched_cause_by_key": {key: miss_cause(key) for key in unmatched},
        "unmatched_cause_counts": _cause_counts(unmatched),
        "page_span": _page_span_row(spans),
        "reason_code": None if matchable else "no_matchable_entries",
    }
