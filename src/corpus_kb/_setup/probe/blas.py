"""BLAS rows and the numpy trials of the install probe.

BLAS provider and version come from numpy's own config view. The thread
sweep runs one fresh subprocess per thread count with the BLAS thread
environment set, so counts cannot leak between candidates (D1 fixed
inputs). Fixed seeds everywhere; no clock reads inside a trial input.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe.writers import BW_LADDER, skip, stable_band

#: Trial shape (D1 fixed inputs): one seeded matrix pair, three passes.
_SWEEP_SCRIPT = """
import os, sys, time
import numpy as np
rng = np.random.default_rng(0)
a = rng.standard_normal((512, 512)).astype(np.float32)
b = rng.standard_normal((512, 512)).astype(np.float32)
np.matmul(a, b)  # warm-up dispatch
times = []
for _ in range(5):
    t0 = time.perf_counter()
    np.matmul(a, b)
    times.append(time.perf_counter() - t0)
times.sort()
med = times[len(times) // 2]
print(f"{2 * 512 ** 3 / med / 1e9:.2f}")
"""

#: Thread counts of the sweep, in registry order (D2).
SWEEP_THREADS: tuple[int, ...] = (1, 2, 4, 6, 8, 12, 16)


def blas_row() -> dict[str, Any]:
    """Which BLAS numpy carries, from numpy's config view."""
    try:
        import numpy as np
    except ImportError:
        return skip("numpy is not installed.")
    info = _numpy_config_dicts(np)
    blas = (info or {}).get("Build Dependencies", {}).get("blas", {})
    if not blas:
        return skip("numpy did not report a BLAS provider.")
    return {
        "provider": str(blas.get("name") or "unknown"),
        "version": str(blas.get("version") or "unknown"),
        "numpy_version": str(np.__version__),
        "source": "numpy-config",
    }


def _numpy_config_dicts(np: Any) -> dict[str, Any] | None:
    """numpy 2.x dict config view; None when the view is absent."""
    show = getattr(np, "show_config", None)
    if show is None:
        return None
    try:
        result = show(mode="dicts")
    except TypeError:
        return None
    return result if isinstance(result, dict) else None


def accelerate_row() -> dict[str, Any]:
    """macOS Accelerate.framework availability; honest skip elsewhere."""
    if sys.platform != "darwin":
        return skip("Accelerate availability is a macOS row.")
    exists = Path("/System/Library/Frameworks/Accelerate.framework").exists()
    return {
        "available": exists,
        "numpy_uses_it": False,  # arm64 numpy wheels bundle OpenBLAS (§14).
        "source": "framework-path",
    }


def dram_bandwidth_trial() -> dict[str, Any]:
    """Streaming float32 pass over a fixed 256 MiB buffer, in GB/s bands."""
    try:
        import numpy as np
    except ImportError:
        return skip("numpy is not installed.")
    rng = np.random.default_rng(0)
    a = rng.standard_normal(64 * 1024 * 1024).astype(np.float32)
    b = np.empty_like(a)
    b[:] = a  # warm the allocator and the cache policy
    times = []
    for _ in range(5):
        t0 = time.perf_counter()
        b[:] = a
        times.append(time.perf_counter() - t0)
    times.sort()
    gbps_samples = sorted((2 * a.nbytes / t) / 1e9 for t in times)
    return {
        "gbps_band": stable_band(gbps_samples, BW_LADDER),
        "buffer_bytes": int(a.nbytes),
        "passes": 5,
        "source": "numpy-copy-pass",
    }


def blas_thread_sweep() -> dict[str, Any]:
    """sgemm flop rate per thread count; one subprocess per count.

    The row carries no winner: plateau thread counts sit within the
    2x decision margin of each other (D3), so the choice cannot be
    deterministic between runs (D4). The binding defers to the Wave 5
    compiled-kernel trial; the measured rates print to the run console.
    """
    try:
        import numpy  # noqa: F401
    except ImportError:
        return skip("numpy is not installed.")
    rates: list[float] = []
    for count in SWEEP_THREADS:
        value = _sweep_one(count)
        if value is None:
            return skip("A sweep subprocess did not answer.")
        rates.append(round(value, 1))
    return {
        "threads": list(SWEEP_THREADS),
        "gflops": rates,
        "matrix": "512x512 float32 sgemm",
        "source": "subprocess-sweep",
    }


def _sweep_one(count: int) -> float | None:
    """Run the sweep script with BLAS threads pinned to ``count``."""
    env = dict(os.environ)
    env["OPENBLAS_NUM_THREADS"] = str(count)
    env["MKL_NUM_THREADS"] = str(count)
    env["OMP_NUM_THREADS"] = str(count)
    try:
        out = subprocess.run(
            [sys.executable, "-I", "-c", _SWEEP_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    try:
        return float(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
