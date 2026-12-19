"""The arena read: one combined scan over the base epoch and the delta.

Search over one tenant's arena is an EXACT scan of the float32 BLAS
default, or — when the binding recorded a compiled-kernel win — the
matching kernel arm (design §4: probe decides, the runtime dispatches):

- ``vram_int8_fused`` (design §14, issue #809): the int8 weights live in
  VRAM; the fused scan plus the device top-k answer from VRAM. The base
  arm runs on the device (materialized outside the delta lock, scored
  under it); the delta rows stay host-side BLAS between compactions.
- ``numba_int8_avx2`` (Wave 5): the int8 GEMV over the mapped copy.
- ``blas_float32`` / ``default``: the numpy BLAS product.

All three arms share one envelope and one score pipeline: rows the
writer landed stay answerable before the next compaction, tombstoned
rows are excluded, and results match the SQL arm's order (zero-drift
rule 9). ANY kernel miss falls back down the arm ladder; a read that
cannot honor its window returns ``None`` and the caller falls back to
SQL — never a short result.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_cache import forget_tenant as forget_mapped
from corpus_kb.kernels.arena_cache import mapped_epoch
from corpus_kb.kernels.arena_delta import DeltaView, delta_lock, delta_view, forget_delta_view
from corpus_kb.kernels.arena_files import ArenaPointer, read_pointer, tenant_dir
from corpus_kb.kernels.arena_scan_int8 import VARIANT, scan_available, scan_scores
from corpus_kb.kernels.arena_vram import VRAM_VARIANT, entry_top, materialized, vram_available
from corpus_kb.kernels.arena_vram import forget_tenant as forget_vram
from corpus_kb.kernels.bindings_reader import resolve_vector_scan_binding

logger = logging.getLogger(__name__)

#: The default kernel variant: the numpy BLAS product, float32.
DEFAULT_VARIANT = "blas_float32"


def forget_arena(root: Any, tenant_id: str) -> None:
    """Drop one tenant's mapped epochs, VRAM copies, and delta maps."""
    key_prefix = str(tenant_dir(root, tenant_id))
    forget_mapped(key_prefix)
    forget_vram(key_prefix)
    forget_delta_view(key_prefix)


def arena_top_k(
    root: Any,
    tenant_id: str,
    model: str,
    query_vector: list[float],
    k: int,
) -> list[tuple[str, float]] | None:
    """Exact top-k cosine over one tenant's arena, or ``None`` on a miss.

    ``None`` means "no usable arena for this request" (no pointer, a
    different model, a dimension mismatch) and the caller falls back to
    the SQL arm. ``[]`` means an honestly empty arena. Never raises:
    every failure path returns ``None`` with a log line.

    Rows come back ordered by (-score, chunk_id) — the engine's
    deterministic order (zero-drift rule 9).
    """
    try:
        pointer = read_pointer(root, tenant_id)
        if pointer is None:
            return None
        if pointer.model != model or len(query_vector) != pointer.dims:
            return None
        binding = resolve_vector_scan_binding()
        wants_int8 = vram_active = False
        if binding.variant == VARIANT:
            if scan_available():
                wants_int8 = True
            else:
                logger.info("The recorded int8 kernel needs numba; the BLAS default runs.")
        elif binding.variant == VRAM_VARIANT:
            if vram_available():
                vram_active = True
            else:
                logger.info(
                    "The recorded VRAM kernel needs cupy, CUDA, and the VRAM floor;"
                    " the host path runs."
                )
        elif binding.variant not in (DEFAULT_VARIANT, "default"):
            logger.info(
                "Arena kernel variant %s has no compiled implementation; the BLAS default runs.",
                binding.variant,
            )
        query = np.asarray(query_vector, dtype=np.float32)
        norm = float(np.sqrt(np.dot(query, query)))
        if norm == 0.0:
            norm = 1.0
        unit_query = query / norm
        # The residency materializes OUTSIDE the delta lock (an upload
        # takes seconds); only the millisecond device scan sits under it.
        resident = (
            materialized(pointer, tenant_dir(root, tenant_id))
            if vram_active and pointer.rows > 0
            else None
        )
        with delta_lock():
            delta = delta_view(root, pointer)
            matrix = ids = None
            int8 = int8_scales = None
            if pointer.rows > 0:
                matrix, ids, int8, int8_scales = mapped_epoch(root, pointer, wants_int8)
            elif delta is None:
                return []
            result = _scan(pointer, matrix, ids, delta, unit_query, k, int8, int8_scales, resident)
            if result is None:
                logger.info("The VRAM arm could not honor its window; the SQL arm answers.")
            return result
    except Exception as exc:
        logger.warning("Arena read fell back to SQL: %s: %s", type(exc).__name__, exc)
        return None


def _vram_pairs(
    resident: Any,
    delta: DeltaView | None,
    unit_query: np.ndarray,
    k: int,
    tomb_count: int,
    base_rows: int,
    delta_rows: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    """The device arm's (candidates, scores), or ``None`` when it missed.

    The window budgets every possible id tombstone, so the live
    candidate pool always covers the k floor (module docstring). The
    arrays are positional: score i rides candidate i.
    """
    if base_rows <= 0 or resident is None:
        return None
    window = min(2 * k + tomb_count, base_rows)
    picked = entry_top(resident, unit_query, window)
    if picked is None:
        return None
    indices, vram_scores = picked
    if delta is not None and delta_rows > 0:
        indices = np.concatenate(
            [indices, np.arange(base_rows, base_rows + delta_rows, dtype=np.int64)]
        )
        vram_scores = np.concatenate([vram_scores, delta.scores(unit_query)])
    return indices, vram_scores


def _host_pairs(
    matrix: Any,
    delta: DeltaView | None,
    unit_query: np.ndarray,
    k: int,
    int8: Any,
    int8_scales: Any,
    base_rows: int,
    delta_rows: int,
) -> tuple[np.ndarray, np.ndarray]:
    """The host arms' full (candidates, scores): the int8 kernel, then BLAS."""
    parts = []
    if base_rows > 0:
        base_scores = None
        if int8 is not None and int8_scales is not None:
            base_scores = scan_scores(int8, int8_scales, unit_query)
        if base_scores is None:
            base_scores = np.asarray(matrix, dtype=np.float32) @ unit_query
        parts.append(base_scores)
    if delta is not None and delta_rows > 0:
        parts.append(delta.scores(unit_query))
    scores = parts[0] if len(parts) == 1 else np.concatenate(parts)
    total = scores.shape[0]
    window = min(k * 2, total)
    if window < total:
        return np.argpartition(-scores, window - 1)[:window], scores
    return np.arange(total), scores


def _scan(
    pointer: ArenaPointer,
    matrix: Any,
    ids: Any,
    delta: DeltaView | None,
    unit_query: np.ndarray,
    k: int,
    int8: Any = None,
    int8_scales: Any = None,
    resident: Any = None,
) -> list[tuple[str, float]] | None:
    """One combined scan: base epoch plus delta, holes excluded.

    The base arm runs the VRAM residency when its copy exists, then the
    int8 kernel, then the BLAS product; the delta arm stays BLAS (small
    between compactions). Under an int8 arm (both VRAM and numba) the
    scores are the quantized kernel's. ``None`` means the VRAM arm could
    not honor its candidate window and the caller falls back to SQL
    rather than answer short.
    """
    base_rows = pointer.rows
    delta_rows = delta.rows if delta is not None else 0
    if base_rows == 0 and delta_rows == 0:
        return []
    tomb_ids = set(delta.tombstone_ids) if delta is not None else set[str]()
    tomb_rows = set(delta.tombstone_rows) if delta is not None else set[int]()

    def decode(index: int) -> str:
        if index < base_rows:
            return bytes(ids[index]).decode("utf-8").rstrip(" ")
        return delta.id_at(index - base_rows) if delta is not None else ""

    def is_hidden(index: int) -> bool:
        """A base row hides by id; a delta row hides by its row number."""
        if index < base_rows:
            return decode(index) in tomb_ids
        return (index - base_rows) in tomb_rows

    picked = _vram_pairs(resident, delta, unit_query, k, len(tomb_ids), base_rows, delta_rows)
    if picked is not None:
        candidates, scores = picked
        full_scores = scores
        window = scores.shape[0]
        total = window
    else:
        candidates, full_scores = _host_pairs(
            matrix, delta, unit_query, k, int8, int8_scales, base_rows, delta_rows
        )
        total = full_scores.shape[0]
        window = min(k * 2, total)
        scores = full_scores[candidates]

    live_floor = min(k, max(base_rows + delta_rows - len(tomb_ids) - len(tomb_rows), 0))
    rows = [
        (-float(score), decode(int(index)), int(index))
        for index, score in zip(candidates.tolist(), scores.tolist(), strict=True)
        if not is_hidden(int(index))
    ]
    if len(rows) < live_floor and picked is None and window < total:
        rows = [
            (-float(full_scores[index]), decode(int(index)), int(index))
            for index in range(total)
            if not is_hidden(int(index))
        ]
    if len(rows) < live_floor and picked is not None:
        return None
    rows.sort(key=lambda item: (item[0], item[1]))
    return [(chunk_id, -neg_score) for neg_score, chunk_id, _ in rows[:k]]
