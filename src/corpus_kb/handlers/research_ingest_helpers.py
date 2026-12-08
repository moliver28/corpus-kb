"""Research-ingest envelope helpers (W8-2 split of research_handler.py).

The batch helpers and the degraded-note machinery live here so
research_handler.py stays under its size ceiling; the producers
(:func:`ResearchHandler.ingest_transcript`, :func:`ingest_path`) import
them. Reasons reuse the search family's vocabulary where it fits
(``no-embedder``) and name the research-specific impairments exactly.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eventsourcing.persistence import IntegrityError

from corpus_kb.errors import ConflictError, CorpusError

__all__ = [
    "REASON_RESEARCH_EMBEDDER_ABSTAINS",
    "REASON_ZERO_EMBED_FALLBACK",
    "aggregate_degraded",
    "batches",
    "error_entry",
    "link_embed_health",
    "save_conflict",
    "zero_degraded",
]

# W8-2: the link embeds came back as the degraded zero-vector marker, so
# the cross_ref similarity ran on unusable vectors (adjacency fallback).
REASON_ZERO_EMBED_FALLBACK = "zero-embed-fallback"

# W8-2: the cycle receipt's reason when the research embedder config would
# abstain on every embedding (the embedder_check verdict).
REASON_RESEARCH_EMBEDDER_ABSTAINS = "research-embedder-abstains"


def zero_degraded() -> dict[str, object]:
    """The clean degraded record: nothing was excluded, nothing impaired."""
    return {"count": 0, "reasons": []}


def link_embed_health(count: int) -> dict[str, object]:
    """The link-embed health note: the degraded-call count and its reason."""
    if count == 0:
        return zero_degraded()
    return {"count": count, "reasons": [REASON_ZERO_EMBED_FALLBACK]}


def aggregate_degraded(results: Iterable[dict[str, Any]]) -> dict[str, object]:
    """Fold the per-file degraded notes into the batch envelope's note."""
    count = 0
    reasons: set[str] = set()
    for entry in results:
        note = entry.get("degraded_excluded")
        if isinstance(note, dict):
            count += int(note.get("count", 0) or 0)
            raw = note.get("reasons")
            if isinstance(raw, (list, tuple)):
                reasons.update(str(reason) for reason in raw)
    return {"count": count, "reasons": sorted(reasons)}


def batches(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def save_conflict() -> ConflictError:
    """The taxonomy conflict for a lost same-source save race (close-out F-3)."""
    return ConflictError(
        "Another ingest of this source saved first. Retry the ingest.",
        remediation="Wait for the running ingest to finish. Then try again.",
    )


def error_entry(file_path: Path, exc: Exception) -> dict[str, Any]:
    """One batch error entry; one file's failure never aborts the batch.

    A raw stream-version conflict maps to the taxonomy's ConflictError.
    That is the same mapping the single-file path applies (issue #371).
    Typed failures carry their taxonomy class in ``error_type``. Other
    failures keep the plain entry shape.
    """
    if isinstance(exc, IntegrityError):
        exc = save_conflict()
    entry: dict[str, Any] = {"status": "error", "path": str(file_path), "error": str(exc)}
    if isinstance(exc, CorpusError):
        entry["error_type"] = exc.error_type
    return entry
