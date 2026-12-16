"""Canonical writers for the install probe outputs (design D1-D10).

Three artifacts per design §4.1: ``machine.json`` (machine facts only,
byte-identical), ``kernel_bindings.json`` (what won), and
``machine_timings.json`` (timing trials, never byte-compared). All are
written canonically: sorted keys, fixed indent, ``schema_version`` first-class.

Byte-identity is by design: ``machine.json`` holds machine facts and no
raw wall-clock timings. Timings live in ``machine_timings.json`` as
noise-gated bands (``quantize_band``, ``stable_band``); a noisy machine
records the honest skip instead of a junk band.

``kernel_bindings.json`` is corpus_kb-internal evidence (D5): per family
it records the candidates, their banded medians, the margin rule and the
deciding rule. Nothing in the shipped runtime reads it yet (Wave 0
writers only); ``kernel_registry`` in Wave 5 will.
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

#: Sparse ladder for bandwidth and flop rates. Edges sit mid-gap away
#: from the dev box physics (31 GB/s dram, 115-433 GFLOP/s sweep).
BW_LADDER: tuple[float, ...] = (3.0, 8.0, 24.0, 70.0, 240.0, 850.0)

#: Canonical artifact file names (machine facts, timing trials, bindings).
MACHINE_FILE = "machine.json"
BINDINGS_FILE = "kernel_bindings.json"
TIMINGS_FILE = "machine_timings.json"

#: Kernel families with no trial candidates yet (Waves 1/1c/3/4/5 land
#: them); the bound ones: vector_write_route, blas_threads, storage_engine.
DEFAULT_FAMILIES: tuple[str, ...] = (
    "vector_scan",
    "arena_derivation",
    "solve",
    "approximate_index",
    "model_runtime",
)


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


def resolve_bindings(measured: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """D2 pure resolver: bindings as a function of the measured table.

    Deterministic rules (D3/D4): a candidate replaces the default only
    past the documented margin; ties fall back to the smaller value.
    The trial rows enter as bands, so noise cannot flip a decision
    unless the physics move across a band edge.
    """
    bindings: dict[str, dict[str, Any]] = {}

    # vector_write_route: bound-list vs text-literal cost (§12.3). The
    # engine default is the text literal; a list bind replaces it only
    # when two bands faster (about 3x or better).
    bind_row = measured["trials"]["query_bind"]
    default_route = "text_literal"
    if is_skip(bind_row):
        bindings["vector_write_route"] = {
            "chosen": default_route,
            "decided_by": "default",
            "reason": "The bind trial did not run; the engine default stands.",
        }
    else:
        list_band = bind_row["list_2560_ms_band"]
        text_band = bind_row["text_vector_2560_ms_band"]
        # Positive when the text literal is the slower route.
        margin = _band_margin(text_band, list_band, FINE_MS_EDGES)
        chosen = "bound_list" if margin >= 2 else default_route
        bindings["vector_write_route"] = {
            "chosen": chosen,
            "decided_by": "measured",
            "margin_bands": margin,
            "rule": "The route wins only two bands faster than the default text literal.",
        }

    # blas_threads: deferred. The Wave 0 sweep measures the plateau, but
    # plateau thread counts sit inside the 2x margin of each other
    # (D3), and a winner flipped between runs on the dev box (D4) — so
    # the binding waits for the Wave 5 golden-tensor trial.
    bindings["blas_threads"] = {
        "chosen": "default",
        "decided_by": "deferred",
        "reason": (
            "The sweep rates sit inside the decision margin between"
            " plateau counts; the Wave 5 trial decides the binding."
        ),
    }

    # storage_engine: written from the measured cores and RAM (§4.2), so
    # the values do not drift with library defaults.
    cores_row = measured["hardware"]["cores"]
    ram_row = measured["hardware"]["ram_bytes"]
    physical = 0
    if isinstance(cores_row, dict) and cores_row.get("status") != "skipped":
        physical = int(cores_row.get("physical") or 0)
    ram_bytes = 0
    if isinstance(ram_row, dict) and ram_row.get("status") != "skipped":
        ram_bytes = int(ram_row.get("bytes") or 0)
    threads = max(1, physical or 1)
    limit_gb = int(ram_bytes * 6 // 10_000_000_000)  # 0.6 of RAM, floored GB
    bindings["storage_engine"] = {
        "chosen": {"threads": threads, "memory_limit_gb": limit_gb},
        "decided_by": "derived",
        "rule": "Threads from measured physical cores; memory limit from 0.6 of RAM.",
    }

    for family in DEFAULT_FAMILIES:
        bindings[family] = {
            "chosen": "default",
            "decided_by": "default",
            "reason": "No candidates in this schema version; later waves land them.",
        }
    return bindings


def band_index(band: str, edges: tuple[float, ...]) -> int:
    """Position of a band name in its ladder; -1 when unknown."""
    low = 0.0
    for index, edge in enumerate(edges):
        if band == f"b{low:g}_{edge:g}":
            return index
        low = edge
    return len(edges) if band == f"b{edges[-1]:g}_inf" else -1


def _band_margin(a: str, b: str, edges: tuple[float, ...] = MS_BAND_EDGES) -> int:
    """How many bands ``a`` sits above ``b`` (negative when below)."""
    ia, ib = band_index(a, edges), band_index(b, edges)
    if ia < 0 or ib < 0:
        return 0
    return ia - ib


def bindings_payload(fingerprint: str, bindings: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Assemble the kernel_bindings.json payload (D5/D8)."""
    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "fingerprint_id": fingerprint,
        "bindings": bindings,
    }
