"""The Wave 5 compiled-kernel trial: the rows behind the vector_scan binding.

Two candidates run against the BLAS float32 scan on one deterministic
matrix at the arena scale (106k x 2560 distinct normals, seed 106000;
the arena_gate recipe):

- ``numba_int8``: per-row symmetric int8 weights, float query, one
  numba parallel kernel (design §14, the Windows split CPU row).
- ``vram_int8_fused``: the int8 matrix resident in VRAM, one fused
  scan kernel plus a device top-k (the GPU row; probe VRAM >= 8 GB).

Each candidate runs TWO passes in this process; a candidate can win
only when both passes clear the gate (D4). Reduced-scale runs record
``scale`` facts the resolver ignores — only a full-scale trial moves a
binding. Large pages carry no trial here: the probe's ``pages`` rows
state the privilege, and a machine without it keeps the default.

cupy reaches this module through an importlib seam (the house pattern
for opt-in accelerators). The GPU row skips honestly when cupy is
absent; the base install never needs it.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import numpy as np

from corpus_kb._setup.probe import kernel_trial_gpu
from corpus_kb._setup.probe.writers import KERNEL_MS_EDGES, stable_band

#: Full-scale trial shape: the arena scale the program gate names.
TRIAL_ROWS = 106_000
TRIAL_DIMS = 2560
TRIAL_SEED = 106_000

#: The reduced test shape: fast, and the resolver ignores its evidence.
TRIAL_SMOKE: dict[str, int] = {"rows": 256, "dims": 64, "passes": 2, "reps": 8}


def trial_scale_args(scale: str) -> dict[str, int]:
    """The trial shape for one scale name; full arena scale is the default."""
    return dict(TRIAL_SMOKE) if scale == "smoke" else {}


#: The GPU residency gate from the design §14 table (VRAM bytes).
VRAM_GATE_BYTES = 8 * 1024 * 1024 * 1024

#: The amortized-cycle rule: the residency row wins when its cycle
#: clears 2x at or before this many reads per epoch.
VRAM_BREAK_EVEN_LIMIT = 1000

#: Reads-per-epoch points of the amortized cycle curve.
CYCLE_READS: tuple[int, ...] = (100, 200, 400, 800, 1600)

#: The recorded derive cost on the reference box (seconds, 5.3-6.6);
#: identical on both sides of the cycle ratio, so the midpoint is a
#: constant input (D1), not a claim.
DERIVE_BASE_MS = 6000.0


def vector_scan_trial(
    out_dir: Path,
    rows: int = TRIAL_ROWS,
    dims: int = TRIAL_DIMS,
    passes: int = 2,
    reps: int = 64,
) -> dict[str, Any]:
    """Run the kernel trial and return the machine_timings row."""
    del out_dir  # the trial holds arrays in memory; no fixture files
    try:
        matrix, queries = _trial_matrix(rows, dims)
    except MemoryError:
        return {"status": "skipped", "reason": "The trial matrix did not fit in RAM."}
    row: dict[str, Any] = {
        "status": "measured",
        "scale": {"rows": rows, "dims": dims, "passes": passes, "reps": reps},
        "accuracy_note": "Score cost: see docs/research/perf-w5-kernel-trials.md.",
    }
    blas_p50s: list[float] = []
    int8_passes: list[dict[str, Any]] = []
    gpu_passes: list[dict[str, Any]] = []
    for pass_index in range(passes):
        query = queries[pass_index % queries.shape[0]]
        blas_ms = _blas_cell(matrix, query, reps)
        blas_p50s.append(blas_ms)
        row["blas_float32_p50_ms_band"] = stable_band(blas_p50s, KERNEL_MS_EDGES)
        int8_passes.append(_int8_pass(matrix, query, reps, pass_index == 0))
        gpu_passes.append(kernel_trial_gpu.gpu_pass(matrix, query, reps, pass_index == 0))
    row["numba_int8"] = _candidate_row(int8_passes, blas_p50s)
    row["vram_int8_fused"] = _candidate_row(gpu_passes, blas_p50s)
    return row


def _trial_matrix(rows: int, dims: int) -> tuple[np.ndarray, np.ndarray]:
    """The deterministic distinct-normal matrix plus two unit queries."""
    rng = np.random.default_rng(TRIAL_SEED)
    matrix = rng.standard_normal((rows, dims), dtype=np.float32)
    norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))[:, None]
    norms[norms == 0.0] = 1.0
    matrix /= norms
    queries = np.ascontiguousarray(matrix[:2])  # stored vectors as queries
    return matrix, queries


def _p50(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[len(ordered) // 2]


def _timed_ms(call: Any, reps: int) -> list[float]:
    samples = []
    for _ in range(reps):
        started = time.perf_counter()
        call()
        samples.append((time.perf_counter() - started) * 1000.0)
    return samples


def _blas_cell(matrix: np.ndarray, query: np.ndarray, reps: int) -> float:
    """The current binding's op: BLAS product plus argpartition top-10."""
    scores = np.empty(matrix.shape[0], dtype=np.float32)

    def one() -> None:
        np.matmul(matrix, query, out=scores)
        np.argpartition(-scores, 9)[:10]

    samples = _timed_ms(one, reps)
    return _p50(samples)


def _int8_pass(matrix: np.ndarray, query: np.ndarray, reps: int, cold: bool) -> dict[str, Any]:
    """One int8 candidate pass; an honest skip when numba is absent."""
    try:
        from corpus_kb.kernels.arena_scan_int8 import quantize_matrix, scan_available, scan_scores
    except ImportError as exc:
        return {"status": "skipped", "reason": f"numba is missing: {exc}"}
    if not scan_available():
        return {"status": "skipped", "reason": "numba is not installed."}
    started = time.perf_counter()
    weights, scales = quantize_matrix(matrix)
    quantize_ms = (time.perf_counter() - started) * 1000.0
    samples = _timed_ms(lambda: scan_scores(weights, scales, query), reps)
    p50 = _p50(samples)
    return {
        "status": "measured",
        "threads": os.cpu_count() or 0,
        "threads_source": "os-cpu-count (numba's default parallel width)",
        "quantize_ms": round(quantize_ms, 1),
        "p50_ms": round(p50, 3),
        "p50_ms_band": stable_band(samples, KERNEL_MS_EDGES),
        "cold": cold,
    }


def _cycle_curve(fixed_ms: float, op_ms: float, cpu_op_ms: float) -> dict[str, float]:
    """CPU cycle over GPU cycle, by reads per epoch (see DERIVE_BASE_MS).

    The CPU side pays the same derive plus the measured BLAS op per
    read; the GPU side adds the measured residency fixed cost and pays
    the measured GPU op per read. Same inputs both sides (D1).
    """
    curve = {}
    for reads in CYCLE_READS:
        cpu = DERIVE_BASE_MS + reads * cpu_op_ms
        gpu = DERIVE_BASE_MS + fixed_ms + reads * op_ms
        curve[str(reads)] = round(cpu / gpu, 2) if gpu > 0 else 0.0
    return curve


def _break_even(fixed_ms: float, op_ms: float, cpu_op_ms: float) -> int:
    """First curve point at or past 2x, else -1 (no point clears it)."""
    for reads in CYCLE_READS:
        cpu = DERIVE_BASE_MS + reads * cpu_op_ms
        gpu = DERIVE_BASE_MS + fixed_ms + reads * op_ms
        if gpu > 0 and cpu / gpu >= 2.0:
            return reads
    return -1


def _candidate_row(passes: list[dict[str, Any]], blas_p50s: list[float]) -> dict[str, Any]:
    """Collapse the per-pass rows into the resolver's candidate row.

    The GPU candidate also carries the amortized-cycle evidence: the
    fixed residency cost against the measured CPU side, with the
    break-even read count the design gate names.
    """
    if any(pass_row.get("status") == "skipped" for pass_row in passes):
        skipped = next(p for p in passes if p.get("status") == "skipped")
        return {"status": "skipped", "reason": str(skipped.get("reason", "not run"))}
    ratios = []
    for pass_row, blas_p50 in zip(passes, blas_p50s, strict=True):
        ratio = blas_p50 / pass_row["p50_ms"] if pass_row["p50_ms"] > 0 else 0.0
        ratios.append(round(ratio, 2))
    row: dict[str, Any] = {
        "status": "measured",
        "passes": passes,
        "ratios": ratios,
        "min_ratio": min(ratios),
    }
    if passes and "quantize_ms" in passes[-1] and "upload_ms" in passes[-1]:
        fixed = passes[-1]["quantize_ms"] + passes[-1]["upload_ms"]
        op_ms = passes[-1]["p50_ms"]
        cpu_op_ms = blas_p50s[-1] if blas_p50s else 0.0
        row["fixed_residency_ms"] = round(fixed, 1)
        row["cycle_ratio"] = _cycle_curve(fixed, op_ms, cpu_op_ms)
        row["break_even_reads"] = _break_even(fixed, op_ms, cpu_op_ms)
    return row
