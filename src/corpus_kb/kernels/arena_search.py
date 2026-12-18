"""The arena read: BLAS matrix product + argpartition top-k.

Search over one tenant's arena is one float32 matrix-vector product and
an ``argpartition`` cut — an EXACT scan (the envelope's ``exact_scan``
honesty mode stays truthful; this is not an approximation). The scan
covers the base epoch AND the write-side delta rows (latency pass Wave
1c): rows the writer landed stay answerable before the next compaction,
with tombstoned rows excluded, so results still match the SQL arm.

The kernel variant comes from ``kernel_bindings.json`` when a fresh
probe result exists and stays the numpy BLAS default when it does not
(design §4 fallback: a machine with no probe still runs). Loaded epochs
stay memory-mapped and shared per process; the cache holds at most two
tenants and forgets an old epoch when a new one publishes.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_delta import DeltaView, delta_lock, delta_view, forget_delta_view
from corpus_kb.kernels.arena_files import (
    ArenaPointer,
    int8_epoch_files,
    load_epoch,
    read_pointer,
    tenant_dir,
)
from corpus_kb.kernels.arena_scan_int8 import VARIANT, scan_available, scan_scores
from corpus_kb.kernels.bindings_reader import resolve_vector_scan_binding

logger = logging.getLogger(__name__)

#: Maximum tenants whose epochs stay mapped in one process (each mmap
#: is page-backed; two covers a serving tenant plus a switching one).
_CACHE_LIMIT = 2

#: The default kernel variant: the numpy BLAS product, float32.
DEFAULT_VARIANT = "blas_float32"


@dataclass
class _Loaded:
    """One mapped epoch and its cache bookkeeping.

    ``int8`` and ``int8_scales`` hold the Wave 5 kernel copy (memory
    maps) when the recorded binding named the int8 variant and the
    derive wrote the files; both stay ``None`` otherwise.
    """

    pointer: ArenaPointer
    matrix: Any
    ids: Any
    touched: float
    int8: Any = None
    int8_scales: Any = None


_loaded: dict[tuple[str, int], _Loaded] = {}
_lock = threading.Lock()


def forget_arena(root: Any, tenant_id: str) -> None:
    """Drop any mapped epoch and delta maps for one tenant."""
    key_prefix = str(tenant_dir(root, tenant_id))
    with _lock:
        for key in [key for key in _loaded if key[0] == key_prefix]:
            entry = _loaded.pop(key)
            _close(entry)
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
        wants_int8 = False
        if binding.variant == VARIANT:
            if scan_available():
                wants_int8 = True
            else:
                logger.info("The recorded int8 kernel needs numba; the BLAS default runs.")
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
        with delta_lock():
            delta = delta_view(root, pointer)
            matrix = ids = None
            int8 = int8_scales = None
            if pointer.rows > 0:
                matrix, ids, int8, int8_scales = _mapped(root, pointer, wants_int8)
            elif delta is None:
                return []
            return _scan(pointer, matrix, ids, delta, unit_query, k, int8, int8_scales)
    except Exception as exc:
        logger.warning("Arena read fell back to SQL: %s: %s", type(exc).__name__, exc)
        return None


def _scan(
    pointer: ArenaPointer,
    matrix: Any,
    ids: Any,
    delta: DeltaView | None,
    unit_query: np.ndarray,
    k: int,
    int8: Any = None,
    int8_scales: Any = None,
) -> list[tuple[str, float]]:
    """One combined scan: base epoch plus delta, holes excluded.
    The base arm runs the int8 kernel when its mapped copy exists and
    the BLAS product otherwise; the delta arm stays BLAS (small between
    compactions). Under the int8 arm the scores are the quantized
    kernel's.
    """
    base_rows = pointer.rows
    parts = []
    if base_rows > 0:
        base_scores = None
        if int8 is not None and int8_scales is not None:
            base_scores = scan_scores(int8, int8_scales, unit_query)
        if base_scores is None:
            base_scores = np.asarray(matrix, dtype=np.float32) @ unit_query
        parts.append(base_scores)
    if delta is not None and delta.rows > 0:
        parts.append(delta.scores(unit_query))
    if not parts:
        return []
    scores = parts[0] if len(parts) == 1 else np.concatenate(parts)

    def decode(index: int) -> str:
        if index < base_rows:
            return bytes(ids[index]).decode("utf-8").rstrip(" ")
        return delta.id_at(index - base_rows) if delta is not None else ""

    tomb_ids = set(delta.tombstone_ids) if delta is not None else set[str]()
    tomb_rows = set(delta.tombstone_rows) if delta is not None else set[int]()

    def is_hidden(index: int) -> bool:
        """A base row hides by id; a delta row hides by its row number."""
        if index < base_rows:
            return decode(index) in tomb_ids
        return (index - base_rows) in tomb_rows

    total = scores.shape[0]
    hidden_count = len(tomb_ids) + len(tomb_rows)
    live_floor = min(k, max(total - hidden_count, 0))
    window = min(k * 2, total)
    candidates = (
        np.argpartition(-scores, window - 1)[:window] if window < total else np.arange(total)
    )
    rows = [
        (-float(scores[index]), decode(int(index)), int(index))
        for index in candidates
        if not is_hidden(int(index))
    ]
    if len(rows) < live_floor and window < total:
        rows = [
            (-float(scores[index]), decode(int(index)), int(index))
            for index in range(scores.shape[0])
            if not is_hidden(int(index))
        ]
    rows.sort(key=lambda item: (item[0], item[1]))
    return [(chunk_id, -neg_score) for neg_score, chunk_id, _ in rows[:k]]


def _mapped(
    root: Any, pointer: ArenaPointer, wants_int8: bool = False
) -> tuple[Any, Any, Any, Any]:
    """The mapped epoch for one pointer, loaded or cached.

    The cache key carries the int8 want, so a binding change between
    calls maps (or drops) the kernel copy instead of reusing a stale one.
    """
    key = (str(tenant_dir(root, pointer.tenant_id)), pointer.epoch, wants_int8)
    with _lock:
        entry = _loaded.get(key)
        if entry is not None and entry.pointer == pointer:
            entry.touched = time.monotonic()
            return entry.matrix, entry.ids, entry.int8, entry.int8_scales
        if entry is not None:
            _close(_loaded.pop(key))
        directory = tenant_dir(root, pointer.tenant_id)
        matrix, ids = load_epoch(pointer, directory)
        int8 = int8_scales = None
        if wants_int8:
            i8_path, scales_path = int8_epoch_files(directory, pointer.epoch)
            if i8_path.exists() and scales_path.exists():
                shape = (pointer.rows, pointer.dims)
                int8 = np.memmap(i8_path, dtype=np.int8, mode="r", shape=shape)
                int8_scales = np.memmap(
                    scales_path, dtype=np.float32, mode="r", shape=(pointer.rows,)
                )
            else:
                logger.info(
                    "The int8 kernel copy is missing for epoch %s; BLAS runs.", pointer.epoch
                )
        _loaded[key] = _Loaded(
            pointer=pointer,
            matrix=matrix,
            ids=ids,
            touched=time.monotonic(),
            int8=int8,
            int8_scales=int8_scales,
        )
        while len(_loaded) > _CACHE_LIMIT:
            oldest_key = min(_loaded, key=lambda k: _loaded[k].touched)
            _close(_loaded.pop(oldest_key))
        return matrix, ids, int8, int8_scales


def _close(entry: _Loaded) -> None:
    """Release one epoch's mapping (Windows locks need the close)."""
    for view in (entry.matrix, entry.ids, entry.int8, entry.int8_scales):
        mmap = getattr(view, "_mmap", None)
        if mmap is not None:
            mmap.close()
