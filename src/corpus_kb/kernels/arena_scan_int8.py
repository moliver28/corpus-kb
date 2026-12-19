"""The Wave 5 int8 scan kernel: int8 weights, float query, numba backend.

The install trial (design §14, step 5) won this row on the dev box: the
int8 weights-only GEMV answers the 106k x 2560 arena op 3.6x faster than
the BLAS float32 scan (p50 5.1 ms vs 18.5 ms, two passes). The binding
activates ONLY where ``kernel_bindings.json`` records the win; every
other machine keeps the BLAS default. Scores move: int8 rounding puts
the recall@10 floor at 0.9 on the trial pool (the note records the
cost), so the arena arm stays an approximate kernel when this variant
runs and the SQL arm remains the exact reference.

Layering: this module imports numpy and, when present, numba. It
imports neither ``duckdb`` nor ``corpus_kb.storage`` (the kernel rule).
The kernel is deterministic: each row's dot is one thread's sequential
sum, so the same bytes and thread count give the same scores.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

try:  # The accelerator extra; the default binding never needs it.
    import numba
except ImportError:  # pragma: no cover - exercised on machines without numba
    numba = None

logger = logging.getLogger(__name__)

#: The variant name the probe resolver records when the trial wins.
VARIANT = "numba_int8_avx2"

#: Rows per quantize pass; one pass holds the block in L2-sized pieces.
QUANTIZE_CHUNK_ROWS = 8192


def scan_available() -> bool:
    """True when numba is importable, so the compiled kernel can run."""
    return numba is not None


def quantize_rows(data: Any, start: int, stop: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-row symmetric int8 weights plus one scale per row for a block.

    ``scale = max|row| / 127``; a zero row keeps scale 1.0, so its
    scores stay 0 (the SQL arm's zero flag behavior). ``data`` may be a
    memmap: the block copy bounds the peak RAM. Output is
    C-contiguous for the kernel.
    """
    block = np.ascontiguousarray(np.asarray(data[start:stop], dtype=np.float32))
    row_max = np.abs(block).max(axis=1)
    scale = row_max / np.float32(127.0)
    scale[scale == 0.0] = np.float32(1.0)
    quantized = np.rint(block / scale[:, None]).astype(np.int8)
    np.clip(quantized, -127, 127, out=quantized)
    return quantized, scale


def quantize_matrix(matrix: Any) -> tuple[np.ndarray, np.ndarray]:
    """The whole-matrix quantize: chunked calls to :func:`quantize_rows`."""
    data = np.asarray(matrix, dtype=np.float32)
    rows, dims = data.shape
    out = np.empty((rows, dims), dtype=np.int8)
    scales = np.empty(rows, dtype=np.float32)
    for start in range(0, rows, QUANTIZE_CHUNK_ROWS):
        stop = min(start + QUANTIZE_CHUNK_ROWS, rows)
        out[start:stop], scales[start:stop] = quantize_rows(data, start, stop)
    return out, scales


_PRANGE: Any = numba.prange if numba is not None else None


def _build_gemv() -> Any:
    """Compile the int8 GEMV once; None when numba is absent.

    The prange alias is a module global on purpose: numba's parallel
    pass resolves prange by global identity, and this shape was verified
    on the trial box (bit-identical reruns, cache reuse).
    """
    if numba is None or _PRANGE is None:
        return None

    @numba.njit(cache=True, parallel=True, fastmath=True)  # pragma: no cover - numba only
    def gemv(m_i8, m_scales, q_f32, out_scores):  # pragma: no cover - numba only
        """out[row] = sum(m_i8[row, j] * q[j]) * m_scales[row]."""
        rows, dims = m_i8.shape
        for row in _PRANGE(rows):  # type-safe via the module-global alias
            acc = np.float32(0.0)
            for j in range(dims):
                acc += np.float32(m_i8[row, j]) * q_f32[j]
            out_scores[row] = acc * m_scales[row]

    return gemv  # pragma: no cover - numba only


_int8_gemv = _build_gemv()


def scan_scores(m_i8: Any, m_scales: Any, query: np.ndarray) -> np.ndarray | None:
    """The int8 scores for one unit query, or None when numba is absent.

    ``m_i8`` may be a memory map; numba reads it without a copy. The
    caller owns the candidate cut, so this is scores only.
    """
    if _int8_gemv is None:
        return None
    out = np.empty(m_i8.shape[0], dtype=np.float32)  # pragma: no cover - numba only
    _int8_gemv(  # pragma: no cover - numba only
        m_i8, m_scales, np.ascontiguousarray(query, dtype=np.float32), out
    )
    return out  # pragma: no cover - numba only
