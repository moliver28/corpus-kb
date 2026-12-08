"""The fixed 0-4 usability-severity rubric (moved from uxr_method_tools).

Highest matched anchor wins; a row with no anchor match scores 0 and
routes to review. Lexical only: no model, so the rubric runs on every
host, degraded or not. The uxr op imports the rubric; the rows are
screening flags, not measured impact (the note rides the envelope).
"""

from __future__ import annotations

from corpus_kb.labeling.engine import StoredChunk

__all__ = ["SEVERITY_ANCHORS", "SEVERITY_NOTE", "severity_row"]

# The honest note: the anchors screen wording, never measured impact.
SEVERITY_NOTE = (
    "Preset anchor words from the 0-4 severity rubric. Wording is not "
    "measured impact. Check a sample of scored findings by hand."
)

# The 0 (no anchor) default routes the row to review.
SEVERITY_NO_MATCH = 0

# Highest anchor first; the first match decides the score.
SEVERITY_ANCHORS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (
        4,
        ("crash", "data loss", "cannot continue", "loses data", "no way to", "unusable"),
    ),
    (3, ("blocked", "cannot complete", "fails", "broken", "stuck", "unable")),
    (2, ("hard to", "confusing", "struggle", "workaround", "error", "difficult", "misleading")),
    (1, ("annoying", "slow", "minor", "cosmetic", "typo", "unclear", "wording")),
)


def severity_row(chunk: StoredChunk) -> dict[str, object]:
    """One rubric row: highest matched anchor wins, else 0 with review."""
    text = chunk.text.lower()
    for severity, terms in SEVERITY_ANCHORS:
        matched = [term for term in terms if term in text]
        if matched:
            return {
                "chunk_id": chunk.chunk_id,
                "severity": severity,
                "matched_terms": matched,
                "review": False,
            }
    return {
        "chunk_id": chunk.chunk_id,
        "severity": SEVERITY_NO_MATCH,
        "matched_terms": [],
        "review": True,
    }
