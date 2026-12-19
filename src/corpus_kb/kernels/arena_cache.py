"""The mapped-epoch cache (split out of ``arena_search`` at the 250-line
ceiling when the VRAM dispatch joined the read path).

One process holds at most two tenants' epochs mapped (each mmap is
page-backed; two covers a serving tenant plus a switching one). The
cache key carries the int8 want, so a binding change between calls maps
(or drops) the kernel copy instead of reusing a stale one.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_files import (
    ArenaPointer,
    int8_epoch_files,
    load_epoch,
    tenant_dir,
)

logger = logging.getLogger(__name__)

#: Maximum tenants whose epochs stay mapped in one process.
CACHE_LIMIT = 2


@dataclass
class Mapped:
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


_loaded: dict[tuple[str, int, bool], Mapped] = {}
_lock = threading.Lock()


def forget_tenant(key_prefix: str) -> None:
    """Drop any mapped epoch for one tenant (the forget hook)."""
    with _lock:
        for key in [key for key in _loaded if key[0] == key_prefix]:
            entry = _loaded.pop(key)
            close_epoch(entry)


def mapped_epoch(
    root: Any, pointer: ArenaPointer, wants_int8: bool = False
) -> tuple[Any, Any, Any, Any]:
    """The mapped epoch for one pointer, loaded or cached."""
    key = (str(tenant_dir(root, pointer.tenant_id)), pointer.epoch, wants_int8)
    with _lock:
        entry = _loaded.get(key)
        if entry is not None and entry.pointer == pointer:
            entry.touched = time.monotonic()
            return entry.matrix, entry.ids, entry.int8, entry.int8_scales
        if entry is not None:
            close_epoch(_loaded.pop(key))
        directory = tenant_dir(root, pointer.tenant_id)
        matrix, ids = load_epoch(pointer, directory)
        int8 = int8_scales = None
        if wants_int8:
            i8_path, scales_path = int8_epoch_files(directory, pointer.epoch)
            if i8_path.exists() and scales_path.exists():
                int8 = np.memmap(
                    i8_path, dtype=np.int8, mode="r", shape=(pointer.rows, pointer.dims)
                )
                int8_scales = np.memmap(
                    scales_path, dtype=np.float32, mode="r", shape=(pointer.rows,)
                )
            else:
                logger.info(
                    "The int8 kernel copy is missing for epoch %s; BLAS runs.", pointer.epoch
                )
        _loaded[key] = Mapped(
            pointer=pointer,
            matrix=matrix,
            ids=ids,
            touched=time.monotonic(),
            int8=int8,
            int8_scales=int8_scales,
        )
        while len(_loaded) > CACHE_LIMIT:
            oldest_key = min(_loaded, key=lambda k: _loaded[k].touched)
            close_epoch(_loaded.pop(oldest_key))
        return matrix, ids, int8, int8_scales


def close_epoch(entry: Mapped) -> None:
    """Release one epoch's mapping (Windows locks need the close)."""
    for view in (entry.matrix, entry.ids, entry.int8, entry.int8_scales):
        mmap = getattr(view, "_mmap", None)
        if mmap is not None:
            mmap.close()
