"""The GPU half of the Wave 5 kernel trial: VRAM-residency cells.

Split out of ``kernel_trial.py`` (the 250-line ceiling). cupy reaches
this module through an importlib seam (the house pattern for opt-in
accelerators); the row skips honestly when cupy is absent or the
driver refuses — a missing sensor never fails the probe.

The kernel answers from VRAM with no PCIe on the query path. The
timed op covers the fused int8 scan, the device-side top-k, and the
10-row ride back: the only PCIe on the measured path.

The CUDA source is the RUNTIME's (``kernels/arena_vram.SCAN_KERNEL_SOURCE``),
imported — not copied — from ``kernels/vram_kernel`` so the evidence
and the shipped kernel cannot drift apart (zero-drift rule 2).
"""

from __future__ import annotations

import importlib
import time
from typing import Any

import numpy as np

from corpus_kb._setup.probe.writers import KERNEL_MS_EDGES, stable_band
from corpus_kb.kernels.vram_kernel import KERNEL_NAME, SCAN_KERNEL_SOURCE


def gpu_pass(matrix: np.ndarray, query: np.ndarray, reps: int, cold: bool) -> dict[str, Any]:
    """One VRAM candidate pass; an honest skip when cupy is absent."""
    try:
        cp = importlib.import_module("cupy")
    except ImportError:
        return {"status": "skipped", "reason": "cupy is not installed."}
    from corpus_kb.kernels.arena_scan_int8 import quantize_matrix

    started = time.perf_counter()
    weights, scales = quantize_matrix(matrix)
    quantize_ms = (time.perf_counter() - started) * 1000.0
    try:
        upload_started = time.perf_counter()
        weights_gpu = _pinned_upload(cp, weights)
        scales_gpu = cp.asarray(scales)
        query_gpu = cp.asarray(np.ascontiguousarray(query))
        cp.cuda.runtime.deviceSynchronize()
        upload_ms = (time.perf_counter() - upload_started) * 1000.0
        kernel = cp.RawKernel(SCAN_KERNEL_SOURCE, KERNEL_NAME)
        scores_gpu = cp.empty(weights.shape[0], dtype=cp.float32)
        threads = 256
        warps = threads // 32
        blocks = (weights.shape[0] + warps - 1) // warps

        def op() -> None:
            kernel(
                (blocks,),
                (threads,),
                (
                    weights_gpu,
                    scales_gpu,
                    query_gpu,
                    np.int32(weights.shape[0]),
                    np.int32(weights.shape[1]),
                    scores_gpu,
                ),
            )
            cp.cuda.runtime.deviceSynchronize()
            top = cp.argpartition(-scores_gpu, 9)[:10]
            cp.argsort(-scores_gpu[top])
            top.get()

        samples = _timed_ms(op, reps)
    except Exception as exc:  # a missing driver or old runtime never fails the probe
        return {"status": "skipped", "reason": f"The GPU scan did not run: {exc}"}
    return {
        "status": "measured",
        "quantize_ms": round(quantize_ms, 1),
        "upload_ms": round(upload_ms, 1),
        "p50_ms": round(_p50(samples), 3),
        "p50_ms_band": stable_band(samples, KERNEL_MS_EDGES),
        "cold": cold,
    }


def _pinned_upload(cp: Any, host: np.ndarray) -> Any:
    """Upload one host array through pinned staging memory."""
    mem = cp.cuda.alloc_pinned_memory(host.nbytes)
    flat = np.frombuffer(mem, dtype=host.dtype)
    flat[: host.size] = host.ravel()
    device = cp.asarray(flat[: host.size].reshape(host.shape))
    cp.cuda.runtime.deviceSynchronize()
    return device


def _timed_ms(call: Any, reps: int) -> list[float]:
    samples = []
    for _ in range(reps):
        started = time.perf_counter()
        call()
        samples.append((time.perf_counter() - started) * 1000.0)
    return samples


def _p50(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[len(ordered) // 2]
