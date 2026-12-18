"""The arena catch-up and compaction kernels (latency pass Wave 1c).

Design §5.1 lifecycle, extended: on arena open the catch-up extends the
delta from ``chunks_vectors`` — inserts and re-embeds ride the watermark
select, deletes ride an id anti-join — and the compaction step re-derives
the epoch when tombstones pass 10 percent. Both steps reuse the Wave 1
derivation (``derive_arena``, ``FRESHNESS_SQL`` predicates); no second
freshness probe exists. Data enters through the same ``ArrowSource``
Protocol seam: the kernel imports neither duckdb nor storage.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from corpus_kb.kernels.arena_delta import read_delta_meta
from corpus_kb.kernels.arena_derive import ArrowSource, DeriveReport, derive_arena
from corpus_kb.kernels.arena_files import ArenaPointer, read_pointer, tenant_dir
from corpus_kb.kernels.arena_writer import ArenaDeltaWriter
from corpus_kb.kernels.arena_writers import reset_delta, writer_for

logger = logging.getLogger(__name__)

#: Rows that landed after the epoch's watermark (inserts and re-embeds;
#: an update stamps a new ``embedded_at``, so it always shows here).
CATCHUP_SQL = """
SELECT cv.chunk_id, cv.embedding
FROM chunks_vectors cv
JOIN chunks c ON cv.chunk_id = c.chunk_id
JOIN documents d ON c.doc_id = d.doc_id
WHERE cv.tenant_id = ? AND cv.embedding_model = ?
  AND cv.degraded = FALSE AND cv.embedding IS NOT NULL
  AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
  AND cv.embedded_at > ?
"""

#: The reachable id set, over the same predicates as the derivation
#: select (the anti-join side of delete detection).
LIVE_IDS_SQL = """
SELECT cv.chunk_id
FROM chunks_vectors cv
JOIN chunks c ON cv.chunk_id = c.chunk_id
JOIN documents d ON c.doc_id = d.doc_id
WHERE cv.tenant_id = ? AND cv.embedding_model = ?
  AND cv.degraded = FALSE AND cv.embedding IS NOT NULL
  AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
"""

#: Design §5.1: a new epoch is derived when tombstones pass 10 percent.
COMPACT_TOMBSTONE_RATIO = 0.10


@dataclass(frozen=True)
class CatchUpReport:
    """What one catch-up did (for the log line and the gate)."""

    appended: int
    skipped: int
    tombstoned: int
    needs_compact: bool = False
    reason: str | None = None
    seconds: float = 0.0


def catch_up_delta(
    conn: ArrowSource,
    root: Path,
    tenant_id: str,
    model: str,
    probe_total: int,
    probe_watermark: str | None,
) -> CatchUpReport:
    """Extend the delta from the table; say when a re-derive is due.

    Idempotent: a second run over an unchanged table appends nothing and
    skips everything (equal content). Returns ``needs_compact`` for a
    model switch, a missing pointer, an unreadable epoch, tombstones
    past the ratio, or a count that still drifts — the caller then
    compacts (a full re-derive), which is always safe.
    """
    started = time.monotonic()
    pointer = read_pointer(root, tenant_id)
    if pointer is None:
        return _compact("no pointer names an epoch", started)
    if pointer.model != model:
        return _compact("the table model no longer matches the epoch", started)
    if pointer.watermark is None and probe_total > pointer.rows:
        return _compact("the base epoch holds no watermark to select against", started)
    try:
        writer = writer_for(root, tenant_id, pointer)
        tombstoned = _apply_deletes(conn, writer, pointer, probe_total)
        appended, skipped = _apply_appends(conn, writer, pointer, tenant_id, model)
        writer.flush(probe_total, probe_watermark)
    except OSError as exc:
        logger.warning("Arena catch-up re-derives: %s: %s", type(exc).__name__, exc)
        return _compact("the delta files were unwritable", started)
    ratio = _tombstone_ratio(writer, pointer)
    if ratio > COMPACT_TOMBSTONE_RATIO:
        return _compact("tombstones pass 10 percent", started, appended, skipped, tombstoned)
    if writer.live_total(pointer) != probe_total:
        return _compact("the arena count still drifts from the table", started)
    return CatchUpReport(
        appended=appended,
        skipped=skipped,
        tombstoned=tombstoned,
        seconds=time.monotonic() - started,
    )


def compact_arena(conn: ArrowSource, root: Path, tenant_id: str, model: str) -> DeriveReport:
    """Re-derive the epoch from the table and reset the delta.

    This is the design §5.1 compaction step: the derivation kernel stays
    the only writer of epoch files, and the delta resets to empty because
    the new epoch already holds every row. Idempotent: the same table
    content derives byte-identical matrix files.
    """
    report = derive_arena(conn, root, tenant_id, model)
    reset_delta(root, tenant_id)
    return report


def delta_matches(
    root: Path, tenant_id: str, probe_total: int, probe_watermark: str | None
) -> bool:
    """True when the delta needs nothing: verified pair equals the probe.

    No delta at all also matches — a fresh pointer alone served queries
    before the write plane existed, and the contract keeps that shape.
    """
    meta = read_delta_meta(tenant_dir(root, tenant_id))
    if meta is None:
        return True
    return meta.verified_total == probe_total and meta.verified_watermark == probe_watermark


def _apply_deletes(
    conn: ArrowSource, writer: ArenaDeltaWriter, pointer: ArenaPointer, probe_total: int
) -> int:
    """Tombstone arena rows the table no longer reaches (anti-join)."""
    if writer.live_total(pointer) <= probe_total:
        return 0
    rows = conn.execute(LIVE_IDS_SQL, [pointer.tenant_id, pointer.model]).fetchall()
    table_ids = {str(row[0]) for row in rows}
    missing = writer.live_ids() - table_ids
    if not missing:
        return 0
    return writer.tombstone(sorted(missing))


def _apply_appends(
    conn: ArrowSource,
    writer: ArenaDeltaWriter,
    pointer: ArenaPointer,
    tenant_id: str,
    model: str,
) -> tuple[int, int]:
    """Absorb rows above the epoch watermark; idempotent per row."""
    rows = conn.execute(CATCHUP_SQL, [tenant_id, model, pointer.watermark]).fetchall()
    appended = skipped = 0
    for chunk_id, embedding in rows:
        vector = np.asarray(embedding, dtype=np.float32)
        verdict = writer.absorb(str(chunk_id), vector)
        if verdict == "appended":
            appended += 1
        elif verdict == "skipped":
            skipped += 1
    return appended, skipped


def _tombstone_ratio(writer: ArenaDeltaWriter, pointer: ArenaPointer) -> float:
    """Hidden rows over all rows the two planes hold."""
    hidden = writer.tombstone_count()
    denominator = pointer.rows + writer.rows
    return hidden / denominator if denominator else 0.0


def _compact(
    reason: str,
    started: float,
    appended: int = 0,
    skipped: int = 0,
    tombstoned: int = 0,
) -> CatchUpReport:
    """The honest fallback answer: the caller re-derives."""
    return CatchUpReport(
        appended=appended,
        skipped=skipped,
        tombstoned=tombstoned,
        needs_compact=True,
        reason=reason,
        seconds=time.monotonic() - started,
    )


__all__ = [
    "CATCHUP_SQL",
    "COMPACT_TOMBSTONE_RATIO",
    "LIVE_IDS_SQL",
    "CatchUpReport",
    "catch_up_delta",
    "compact_arena",
    "delta_matches",
]
