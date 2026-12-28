"""The frame-qualified concept-recall row (AM-1104, Ruling 2).

Compares the parsed back-of-book index reference against the concept
universe. The universe is a sample frame, not ground truth, so the row
carries the frame label; the matchability audit rides along (crossrefs,
symbol headwords, normalization collisions, bounded unmatched list)
and the page-span summary (Ruling 2). Pure and deterministic.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from corpus_kb.eval.textbook_index_reference import IndexReference
from corpus_kb.eval.textbook_saturation_frame import UniverseRow, is_symbol

__all__ = ["FRAME_LABEL", "MAX_UNMATCHED_LIST", "reference_recall"]

#: The frame-qualified recall label (gate finding AM-1104).
FRAME_LABEL = "index+KeyTerms frame recall"
#: Bound on the unmatched-by-construction list the report carries.
MAX_UNMATCHED_LIST = 100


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
    )[:MAX_UNMATCHED_LIST]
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
        "page_span": {
            "multi_page_entries": sum(1 for span in spans if span > 1),
            "max": max(spans, default=0),
            "mean": round(sum(spans) / len(spans), 3) if spans else None,
        },
        "reason_code": None if matchable else "no_matchable_entries",
    }
