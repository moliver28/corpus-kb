"""The kernel-bindings resolver and its evidence payload (design D2/D5).

Split out of ``writers.py`` (latency pass Wave 0c): the writers module
sat at the 250-line ceiling and the degraded boot rows needed its edge
ladders. Nothing here writes files; the canonical payload assembly and
the pure resolver live together so the resolver stays one seam.

``kernel_bindings.json`` is corpus_kb-internal evidence (D5): per family
it records the candidates, their banded medians, the margin rule and the
deciding rule. Nothing in the shipped runtime reads it yet (Wave 0
writers only); ``kernel_registry`` in Wave 5 will.
"""

from __future__ import annotations

from typing import Any

from corpus_kb._setup.probe.scan_rule import resolve_vector_scan
from corpus_kb._setup.probe.writers import (
    FINE_MS_EDGES,
    MS_BAND_EDGES,
    PROBE_SCHEMA_VERSION,
    READY_MS_EDGES,
    is_skip,
    quantize_band,
)

#: Kernel families with no trial candidates yet (Waves 1/1c/3/4/5 land
#: them); the bound ones: vector_write_route, blas_threads, storage_engine.
DEFAULT_FAMILIES: tuple[str, ...] = (
    "vector_scan",
    "arena_derivation",
    "solve",
    "approximate_index",
    "model_runtime",
)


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
    # the binding stays deferred. The Wave 5 int8 kernel pins its own
    # thread count inside the trial evidence instead.
    bindings["blas_threads"] = {
        "chosen": "default",
        "decided_by": "deferred",
        "reason": (
            "The sweep rates sit inside the decision margin between"
            " plateau counts; the int8 kernel pins its own threads."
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

    # vector_scan (Wave 5): the compiled-kernel trial decides, after the
    # defaults above so a full-scale trial row can replace the default.
    bindings["vector_scan"] = resolve_vector_scan(measured, measured["trials"].get("vector_scan"))
    # model_runtime (Wave 5b, issue #810): the measured keep-alive trial
    # decides; without one, every lane keeps its shipped behavior.
    bindings["model_runtime"] = _resolve_model_runtime(
        measured, measured["trials"].get("model_runtime")
    )
    return bindings


#: The cold-reload gate: at or above this wall a keep-alive pays for
#: itself (the Wave 1 measured cold cost was about 11 s; a warm
#: re-read is about a quarter second).
READY_GATE_MS = 2000.0

#: The resident lane may hold at most this share of measured RAM.
RAM_SHARE_MAX = 0.25

#: The rule text the evidence payload carries.
MODEL_RULE_TEXT = (
    "Keep-alive wins when a cold reload costs at least 2 seconds and"
    " the resident lane holds at most a quarter of RAM; otherwise the"
    " idle unload stays."
)


def _resolve_model_runtime(measured: dict[str, Any], trial_row: Any) -> dict[str, Any]:
    """The model_runtime binding: measured evidence in, one verdict out.

    ``chosen`` is an Ollama keep-alive duration when the trial cleared
    both gates, ``"cold"`` when it measured against, and the default
    row when nothing ran. The runtime omits ``keep_alive`` unless the
    recorded value names a duration (the reader maps ``"cold"`` and the
    default to omit), so an unmeasured machine keeps today's behavior.
    """
    horizon = ""
    if isinstance(trial_row, dict):
        horizon = str(trial_row.get("horizon", "") or "")
    if not isinstance(trial_row, dict) or is_skip(trial_row):
        return {
            "chosen": "default",
            "decided_by": "default",
            "reason": "The model-runtime trial did not run; the lane default stands.",
        }
    band = trial_row.get("re_ready_ms_band")
    if not isinstance(band, str):
        return {
            "chosen": "default",
            "decided_by": "insufficient",
            "reason": "The reload timing was too noisy to band; the lane default stands.",
        }
    resident = trial_row.get("resident_bytes")
    ram_row = measured.get("hardware", {}).get("ram_bytes", {})
    ram = ram_row.get("bytes") if isinstance(ram_row, dict) else None
    if not isinstance(resident, int) or not isinstance(ram, int) or ram <= 0:
        return {
            "chosen": "default",
            "decided_by": "insufficient",
            "reason": "No resident size or RAM fact; the lane default stands.",
        }
    if resident > int(ram * RAM_SHARE_MAX):
        return {
            "chosen": "cold",
            "decided_by": "measured",
            "reason": "The resident lane would hold over a quarter of RAM; the idle unload stays.",
            "rule": MODEL_RULE_TEXT,
        }
    gate_index = _band_gate_index()
    if band_index(band, READY_MS_EDGES) < gate_index:
        return {
            "chosen": "cold",
            "decided_by": "measured",
            "reason": "A cold reload costs under the 2 second gate; the idle unload stays.",
            "rule": MODEL_RULE_TEXT,
        }
    p50 = trial_row.get("re_ready_ms_p50")
    margin = round(float(p50) / READY_GATE_MS, 2) if isinstance(p50, (int, float)) else None
    return {
        "chosen": horizon or "30m",
        "decided_by": "measured",
        "margin": margin,
        "rule": MODEL_RULE_TEXT,
    }


def _band_gate_index() -> int:
    """The band ladder position of the cold-reload gate edge."""
    return band_index(quantize_band(READY_GATE_MS, READY_MS_EDGES), READY_MS_EDGES)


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
