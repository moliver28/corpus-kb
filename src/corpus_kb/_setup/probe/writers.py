"""Canonical writers for the install probe outputs (design D1-D10).

Three artifacts per design §4.1: ``machine.json`` (machine facts only,
byte-identical), ``kernel_bindings.json`` (what won), and
``machine_timings.json`` (timing trials, never byte-compared). All are
written canonically: sorted keys, fixed indent, ``schema_version`` first-class.

Byte-identity is by design: ``machine.json`` holds machine facts and no
raw wall-clock timings. Timings live in ``machine_timings.json`` as
noise-gated bands (``quantize_band``, ``stable_band``); a noisy machine
records the honest skip instead of a junk band.

The bindings resolver and its evidence payload live in
``bindings.py`` (latency pass Wave 0c split: this module sat at the
250-line ceiling when the degraded boot rows needed edge ladders).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

PROBE_SCHEMA_VERSION = 1

#: Millisecond bands for OS-wall timings (refusal walls, list binds);
#: wide edges hold most walls; ``stable_band`` noise-gates the rest.
MS_BAND_EDGES: tuple[float, ...] = (50.0, 150.0, 300.0, 600.0, 1200.0, 2400.0, 4800.0, 9600.0)

#: Fine millisecond bands for SQL-physics timings (bind costs). Edges
#: are 1.5-1.8x apart, so a timing with 15 percent jitter stays put.
FINE_MS_EDGES: tuple[float, ...] = (
    20.0,
    30.0,
    45.0,
    70.0,
    100.0,
    150.0,
    225.0,
    340.0,
    500.0,
    900.0,
    1350.0,
    2000.0,
    3000.0,
    4500.0,
    8500.0,
)

#: Millisecond bands for the degraded rows (search, ingest statements).
DEGRADED_MS_EDGES: tuple[float, ...] = (75.0, 150.0, 320.0, 650.0, 1300.0, 2600.0)

#: Millisecond bands for the degraded boot-to-first-use row (Wave 0c).
#: Edges sit 1.55-1.6x apart; the 1000 edge IS the Wave 0c gate
#: (degraded boot-to-first-usable under 1 s), so a band at or under
#: ``b650_1000`` proves the gate on this machine and the top edges hold
#: cold boots on slow disks.
BOOT_MS_EDGES: tuple[float, ...] = (250.0, 400.0, 650.0, 1000.0, 1600.0, 2600.0, 4200.0)

#: Millisecond bands for the Wave 5 kernel trial: the scan ops sit at
#: 0.3-20 ms at the arena scale, so the ladder opens below one
#: millisecond and the edges sit about 1.6x apart.
KERNEL_MS_EDGES: tuple[float, ...] = (0.5, 1.0, 2.0, 3.5, 6.0, 10.0, 16.0, 26.0, 42.0, 70.0)

#: Millisecond bands for the model-runtime trial's cold reload (Wave 5b,
#: issue #810). The gate edge is the 2000 wall: a reload at or above it
#: pays for a keep-alive; a warm re-read sits far below the first edges.
READY_MS_EDGES: tuple[float, ...] = (250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)

#: Percent bands for the idle-CPU row (Wave 0c). An idle engine holds a
#: fraction of one core; the doublings absorb scheduler jitter and the
#: 50 edge keeps a legitimate multi-core idle spin off ``b50_inf``.
IDLE_CPU_PCT_EDGES: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 50.0)

#: Resident-memory bands for the idle-RSS row (Wave 0c), in MB. The
#: idle server tree (without the parse extras) sits at 128-256 MB on
#: the reference machines; the doublings hold allocation jitter.
IDLE_RSS_MB_EDGES: tuple[float, ...] = (64.0, 128.0, 256.0, 512.0, 1024.0)

#: Sparse ladder for bandwidth and flop rates. Edges sit mid-gap away
#: from the dev box physics (31 GB/s dram, 115-433 GFLOP/s sweep).
BW_LADDER: tuple[float, ...] = (3.0, 8.0, 24.0, 70.0, 240.0, 850.0)

#: Canonical artifact file names (machine facts, timing trials, bindings).
MACHINE_FILE = "machine.json"
BINDINGS_FILE = "kernel_bindings.json"
TIMINGS_FILE = "machine_timings.json"


def skip(reason: str) -> dict[str, str]:
    """Build the honest-skip record used across every probe row."""
    return {"status": "skipped", "reason": reason}


def is_skip(row: object) -> bool:
    """True when the row is a skip record, not a measured row."""
    return isinstance(row, dict) and row.get("status") == "skipped"


def quantize_band(value_ms: float, edges: tuple[float, ...] = MS_BAND_EDGES) -> str:
    """Map a measurement to its band name, e.g. ``b50_150``."""
    low = 0.0
    for edge in edges:
        if value_ms < edge:
            return f"b{low:g}_{edge:g}"
        low = edge
    return f"b{low:g}_inf"


def stable_band(samples_ms: list[float], edges: tuple[float, ...]) -> str | dict[str, str]:
    """Band the median only when the samples are tight (p75/p25 at most 1.5)."""
    s = sorted(samples_ms)
    low, high = s[int(len(s) * 0.25)], s[min(len(s) - 1, int(len(s) * 0.75))]
    if low <= 0.0 < high or (low > 0.0 and high / low > 1.5):
        return skip("The machine timing is too noisy for a stable band.")
    return quantize_band(s[len(s) // 2], edges)


def canonical_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize canonically: sorted keys, 2-space indent, trailing newline.

    ``allow_nan=False`` makes a NaN measurement fail loudly instead of
    leaking a volatile token into a deterministic file.
    """
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
    return (text + "\n").encode("utf-8")


def write_canonical(path: Path, payload: dict[str, Any]) -> None:
    """Write ``payload`` canonically; an idempotent re-run overwrites it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_bytes(payload))


def fingerprint_id(
    os_system: str,
    os_release: str,
    os_version: str,
    cpu_name: str | None,
    cores_physical: int | None,
    ram_bytes: int | None,
    numpy_version: str | None,
    blas_provider: str | None,
    gpu_names: list[str],
) -> str:
    """D7 fingerprint: sha256 over the machine identity tuple, 16 hex chars.

    Exactly the fields design D7 names: OS version, CPU name, cores, RAM,
    numpy version, BLAS backend, GPU names. No hostname, no clock, no
    free-disk or other volatile field joins the tuple.
    """
    parts = [
        os_system,
        os_release,
        os_version,
        cpu_name or "unknown-cpu",
        str(cores_physical or 0),
        str(ram_bytes or 0),
        numpy_version or "unknown-numpy",
        blas_provider or "unknown-blas",
        ",".join(sorted(gpu_names)) or "no-gpu",
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return f"sha256:{digest[:16]}"
