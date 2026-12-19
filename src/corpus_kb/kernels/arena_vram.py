"""The VRAM residency runtime (design §14, issue #809).

When the recorded binding names ``vram_int8_fused`` AND the machine has
cupy, a working CUDA device, and the §14 residency floor (8 GB VRAM),
the int8 arena weights live in VRAM: the fused scan kernel plus the
device top-k answer from VRAM with no PCIe on the query path except the
small candidate ride back (the probe measured 0.93 ms/op at the arena
scale, 2x past the CPU int8 kernel at >= ~800 reads/epoch).

Residency is invalidated, never stale: the cache keys on the epoch
pointer, so a compaction (a new published epoch) re-materializes and
frees the old copy; :func:`forget_tenant` drops one tenant (the same
forget pattern as the mapped epochs and the delta views).

ANY miss falls back to the host path (numba int8 or the BLAS default)
with the same envelope and score semantics: the caller treats a ``None``
from :func:`resident_candidates` as "no VRAM arm this read". cupy
reaches this module through an importlib seam (the house pattern for
opt-in accelerators); the module imports numpy at most without it.

Layering: numpy (and, when present, cupy) only — no duckdb, no
``corpus_kb.storage``, no upward imports (the kernel rule).
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_files import ArenaPointer, epoch_files, int8_epoch_files
from corpus_kb.kernels.arena_scan_int8 import QUANTIZE_CHUNK_ROWS, quantize_rows
from corpus_kb.kernels.vram_kernel import BLOCK_THREADS, KERNEL_NAME, SCAN_KERNEL_SOURCE

logger = logging.getLogger(__name__)

#: The variant name the probe resolver records for the residency win.
VRAM_VARIANT = "vram_int8_fused"

#: The design §14 residency gate: total VRAM at least this many bytes.
VRAM_MIN_BYTES = 8 * 1024 * 1024 * 1024

#: Headroom multiplier over the raw int8 bytes a residency must see free.
_UPLOAD_HEADROOM = 1.2


@dataclass
class _Resident:
    """One tenant's VRAM copy: weights, scales, the compiled kernel."""

    pointer: ArenaPointer
    weights: Any
    scales: Any
    kernel: Any
    touched: float


_resident: dict[str, _Resident] = {}
_lock = threading.Lock()
_device_ok: bool | None = None  # memo: cupy + CUDA + the §14 floor, per process


def forget_device_check() -> None:
    """Clear the device memo (the tests' seam; a fresh probe run uses it)."""
    global _device_ok
    _device_ok = None


def vram_available() -> bool:
    """True when cupy, a CUDA device, and the §14 VRAM floor are present.

    Memoized per process: the driver does not appear mid-flight, and a
    request path must not pay an import probe per read. A raise of any
    kind from the device probe is an honest ``False``.
    """
    global _device_ok
    if _device_ok is not None:
        return _device_ok  # pragma: no cover - single-call process memo (tests reset the seam)
    try:
        cp = importlib.import_module("cupy")
        free, total = cp.cuda.runtime.memGetInfo()
        _device_ok = bool(total >= VRAM_MIN_BYTES and free > 0)
    except Exception:  # pragma: no cover - the no-cupy arm; every test fakes the seam
        _device_ok = False
    return _device_ok


def forget_tenant(key_prefix: str) -> None:
    """Free one tenant's VRAM copy (the writer-side forget hook)."""
    with _lock:
        for key in [key for key in _resident if key.startswith(key_prefix)]:
            entry = _resident.pop(key)
            _release(entry)


def forget_all() -> None:
    """Free every tenant's VRAM copy (the test suite uses it)."""
    with _lock:
        while _resident:
            _release(_resident.pop(next(iter(_resident))))


def _release(entry: _Resident) -> None:
    """Drop one entry's device references (the pool reclaims on GC)."""
    entry.weights = None
    entry.scales = None
    entry.kernel = None


def materialized(pointer: ArenaPointer, directory: Any) -> _Resident | None:
    """The tenant's VRAM copy for this pointer, materialized when needed.

    Call OUTSIDE the delta lock: a first materialization uploads
    megabytes and takes seconds; the lock guards only the delta maps.
    Re-materializes when the pointer moved (compaction). ``None`` on any
    miss (no cupy, no device room, an upload failure) — the caller keeps
    its host arm.
    """
    try:
        cp = importlib.import_module("cupy")
    except ImportError:  # pragma: no cover - the no-cupy arm; tests fake the seam
        return None
    try:
        return _entry_for(cp, pointer, directory)  # pragma: no cover - needs a CUDA device
    except Exception as exc:  # pragma: no cover - device failure path
        logger.warning(
            "The VRAM residency fell back to the host path: %s: %s", type(exc).__name__, exc
        )
        return None


def entry_top(
    entry: _Resident, unit_query: np.ndarray, window: int
) -> tuple[np.ndarray, np.ndarray] | None:
    """The fused scan plus the device top-k for one resident copy.

    Returns ``(row_indices, scores)``, or ``None`` when the device
    failed this read (the caller keeps its host arm). Call under the
    delta lock: the launch is a millisecond-scale device op.
    """
    try:
        cp = importlib.import_module("cupy")  # pragma: no cover - needs a CUDA device
        return _scan_top(cp, entry, unit_query, window)  # pragma: no cover - needs a CUDA device
    except Exception as exc:  # pragma: no cover - device failure path
        logger.warning("The VRAM scan fell back to the host path: %s: %s", type(exc).__name__, exc)
        return None


def _entry_for(cp: Any, pointer: ArenaPointer, directory: Any) -> _Resident | None:
    """The resident copy for this pointer, materialized when needed."""
    key = str(directory)
    with _lock:
        entry = _resident.get(key)
        if (
            entry is not None and entry.pointer == pointer
        ):  # pragma: no cover - one epoch per test process
            entry.touched = time.monotonic()
            return entry
        if entry is not None:
            _release(_resident.pop(key))
    weights, scales = _materialize(cp, pointer, directory)
    if weights is None:
        return None
    kernel = cp.RawKernel(SCAN_KERNEL_SOURCE, KERNEL_NAME)
    with _lock:
        _resident[key] = _Resident(
            pointer=pointer,
            weights=weights,
            scales=scales,
            kernel=kernel,
            touched=time.monotonic(),
        )
        return _resident[key]


def _materialize(cp: Any, pointer: ArenaPointer, directory: Any) -> tuple[Any, Any]:
    """Upload the int8 arena copy; ``(None, None)`` on any miss.

    The pre-quantized epoch files are the fast source (the derive wrote
    them under this binding); without them the float32 epoch quantizes
    block by block, so no full-size host copy is paid.
    """
    rows, dims = pointer.rows, pointer.dims
    if rows == 0 or not _free_bytes_ok(cp, rows * dims + rows * 4):
        return None, None
    i8_path, scales_path = int8_epoch_files(directory, pointer.epoch)
    if i8_path.exists() and scales_path.exists():
        i8 = np.memmap(i8_path, dtype=np.int8, mode="r", shape=(rows, dims))
        sc = np.memmap(scales_path, dtype=np.float32, mode="r", shape=(rows,))
        return _upload(cp, i8), cp.asarray(sc)
    f32_path, _ids = epoch_files(directory, pointer.epoch)  # pragma: no cover - device loop
    matrix = np.memmap(
        f32_path, dtype=np.float32, mode="r", shape=(rows, dims)
    )  # pragma: no cover - device loop
    weights = cp.empty((rows, dims), dtype=cp.int8)  # pragma: no cover - device loop
    scales = cp.empty(rows, dtype=cp.float32)  # pragma: no cover - device loop
    for start in range(0, rows, QUANTIZE_CHUNK_ROWS):  # pragma: no cover - device loop
        stop = min(start + QUANTIZE_CHUNK_ROWS, rows)  # pragma: no cover - device loop
        block_q, block_s = quantize_rows(matrix, start, stop)  # pragma: no cover - device loop
        weights[start:stop] = cp.asarray(block_q)  # pragma: no cover - device loop
        scales[start:stop] = cp.asarray(block_s)  # pragma: no cover - device loop
    cp.cuda.runtime.deviceSynchronize()  # pragma: no cover - device loop
    return weights, scales  # pragma: no cover - device loop


def _free_bytes_ok(cp: Any, need_bytes: int) -> bool:
    """Free VRAM covers the copy with headroom (else an honest skip)."""
    free, total = cp.cuda.runtime.memGetInfo()  # pragma: no cover - needs a CUDA device
    if total < VRAM_MIN_BYTES:  # pragma: no cover - needs a CUDA device
        return False
    return bool(free >= int(need_bytes * _UPLOAD_HEADROOM))


def _upload(cp: Any, host: np.ndarray) -> Any:
    """One pinned-staging upload of a host array (the trial's shape)."""
    mem = cp.cuda.alloc_pinned_memory(host.nbytes)
    flat = np.frombuffer(mem, dtype=host.dtype)
    flat[: host.size] = host.ravel()
    device = cp.asarray(flat[: host.size].reshape(host.shape))
    cp.cuda.runtime.deviceSynchronize()
    return device


def _scan_top(
    cp: Any, entry: _Resident, unit_query: np.ndarray, window: int
) -> tuple[np.ndarray, np.ndarray]:
    """The fused scan plus the device top-k; the small ride back."""
    weights = entry.weights
    rows, dims = weights.shape
    query_gpu = cp.asarray(np.ascontiguousarray(unit_query, dtype=np.float32))
    scores_gpu = cp.empty(rows, dtype=cp.float32)
    warps = BLOCK_THREADS // 32
    blocks = (rows + warps - 1) // warps
    entry.kernel(
        (blocks,),
        (BLOCK_THREADS,),
        (weights, entry.scales, query_gpu, np.int32(rows), np.int32(dims), scores_gpu),
    )
    cp.cuda.runtime.deviceSynchronize()
    cut = min(max(window, 1), rows)
    top = cp.argpartition(-scores_gpu, cut - 1)[:cut]
    indices = top.get()
    scores = scores_gpu[top].get()
    return np.asarray(indices, dtype=np.int64), np.asarray(scores, dtype=np.float32)
