"""The arena read: BLAS matrix product + argpartition top-k.

Search over one tenant's arena is one float32 matrix-vector product and
an ``argpartition`` cut — an EXACT scan over the full matrix (the
envelope's ``exact_scan`` honesty mode stays truthful; this is not an
approximation). The kernel variant comes from ``kernel_bindings.json``
when a fresh probe result exists and stays the numpy BLAS default when
it does not (design §4 fallback: a machine with no probe still runs).

Loaded epochs stay memory-mapped and shared per process; the cache holds
at most two tenants and forgets an old epoch when a new one publishes.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_files import ArenaPointer, load_epoch, read_pointer, tenant_dir
from corpus_kb.kernels.bindings_reader import resolve_vector_scan_binding

logger = logging.getLogger(__name__)

#: Maximum tenants whose epochs stay mapped in one process (each mmap
#: is page-backed; two covers a serving tenant plus a switching one).
_CACHE_LIMIT = 2

#: The default kernel variant: the numpy BLAS product, float32.
DEFAULT_VARIANT = "blas_float32"


@dataclass
class _Loaded:
    """One mapped epoch and its cache bookkeeping."""

    pointer: ArenaPointer
    matrix: Any
    ids: Any
    touched: float


_loaded: dict[tuple[str, int], _Loaded] = {}
_lock = threading.Lock()


def forget_arena(root: Any, tenant_id: str) -> None:
    """Drop any mapped epoch for one tenant (tests and cleanup use it)."""
    key_prefix = str(tenant_dir(root, tenant_id))
    with _lock:
        for key in [key for key in _loaded if key[0] == key_prefix]:
            entry = _loaded.pop(key)
            _close(entry)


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
        if pointer is None or pointer.rows == 0:
            return [] if pointer is not None and pointer.rows == 0 else None
        if pointer.model != model or len(query_vector) != pointer.dims:
            return None
        binding = resolve_vector_scan_binding()
        if binding.variant not in (DEFAULT_VARIANT, "default"):
            logger.info(
                "Arena kernel variant %s has no compiled implementation; the BLAS default runs.",
                binding.variant,
            )
        matrix, ids = _mapped(root, pointer)
        query = np.asarray(query_vector, dtype=np.float32)
        norm = float(np.sqrt(np.dot(query, query)))
        if norm == 0.0:
            norm = 1.0
        scores = np.asarray(matrix, dtype=np.float32) @ (query / norm)
        take = min(k, pointer.rows)
        cut = np.argpartition(-scores, take - 1)[:take]
        order = sorted(
            (-float(scores[index]), _id_at(ids, pointer.id_stride, index), int(index))
            for index in cut
        )
        return [
            (_id_at(ids, pointer.id_stride, index), -neg_score) for neg_score, _, index in order
        ]
    except Exception as exc:
        logger.warning("Arena read fell back to SQL: %s: %s", type(exc).__name__, exc)
        return None


def _mapped(root: Any, pointer: ArenaPointer) -> tuple[Any, Any]:
    """The mapped epoch for one pointer, loaded or cached."""
    key = (str(tenant_dir(root, pointer.tenant_id)), pointer.epoch)
    with _lock:
        entry = _loaded.get(key)
        if entry is not None and entry.pointer == pointer:
            entry.touched = time.monotonic()
            return entry.matrix, entry.ids
        if entry is not None:
            _close(_loaded.pop(key))
        matrix, ids = load_epoch(pointer, tenant_dir(root, pointer.tenant_id))
        _loaded[key] = _Loaded(pointer=pointer, matrix=matrix, ids=ids, touched=time.monotonic())
        while len(_loaded) > _CACHE_LIMIT:
            oldest_key = min(_loaded, key=lambda k: _loaded[k].touched)
            _close(_loaded.pop(oldest_key))
        return matrix, ids


def _id_at(ids: Any, stride: int, index: int) -> str:
    """One padded id row, decoded."""
    return bytes(ids[index]).decode("utf-8").rstrip(" ")


def _close(entry: _Loaded) -> None:
    """Release one epoch's mapping (Windows locks need the close)."""
    for view in (entry.matrix, entry.ids):
        mmap = getattr(view, "_mmap", None)
        if mmap is not None:
            mmap.close()
