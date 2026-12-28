"""Bit-level saturation probes for one stored textbook index.

Three offline probes over vectors the ingest already stored (2026-12-26
round; record-only, every threshold below is PROPOSED for the next
round's gates):

* ``int8_fidelity`` — cosine between each stored float32 vector and its
  int8 dequantized twin. This measures what issue #811's two-stage fix
  protects: the stored index and the scanned scores stay exact even
  when an int8 arena kernel runs.
* ``residual_bands`` — the generalized exhaustiveness residual: each
  chunk's best cosine against the concept prototypes, with P10/P50/P90
  bands plus the share of chunks above the PROPOSED tau candidates.
* ``saturation_curve`` — the concept-discovery verdict, re-based on
  2026-12-27 to the per-step rate series (Ruling 5 of the scoreboard
  gate). The old cumulative slope was positive by construction and its
  plateau could never honestly fire (AM-1103); that path is deleted.

The math reuses the coding-research primitives (``exhaustiveness``) and
the int8 kernel's own quantizer (``kernels.arena_scan_int8``); this
module adds only the textbook wiring and never touches the database.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, cast

import numpy as np

from corpus_kb.kernels.arena_scan_int8 import quantize_matrix
from corpus_kb.research.exhaustiveness import (
    coverage_curve_slope,
    max_cos_by_id,
    percentile_bands,
    unit_rows,
)

#: The residual shares this round records as PROPOSED gates for later.
PROPOSED_TAUS = (0.30, 0.40, 0.50)

#: The plateau window is never shorter than this many rate steps.
SATURATION_WINDOW_MIN = 10
#: The plateau window is this share of the series, rounded up.
SATURATION_WINDOW_SHARE = 0.05
#: PROPOSED plateau epsilon for the window slope, in concepts per step
#: (never a gate this round).
SATURATION_EPSILON_SLOPE = 0.05
#: PROPOSED plateau epsilon for the window mean rate, in concepts per
#: step (never a gate this round).
SATURATION_EPSILON_RATE = 0.05


def _tau_key(tau: float) -> str:
    """The report key for one tau, e.g. ``share_above_0_30``."""
    return "share_above_" + f"{tau:.2f}".replace(".", "_")


def int8_fidelity(vectors: Sequence[Sequence[float]]) -> dict[str, float | int]:
    """Cosine between each stored vector and its int8 dequantized twin.

    Zero vectors stay zero through both normalizations, so their
    fidelity is 0 by the same rule the SQL arm's zero flag uses.
    """
    matrix = np.asarray(list(vectors), dtype=np.float32)
    if matrix.size == 0:
        return {"min": 0.0, "mean": 0.0, "p5": 0.0, "n": 0}
    if matrix.ndim == 1:
        matrix = matrix.reshape(1, -1)
    quantized, scales = quantize_matrix(matrix)
    # unit_rows reads rows as Sequence[Sequence[float]]; the float32
    # matrices satisfy that shape, but the numpy stubs need the cast.
    rebuilt = unit_rows(
        cast("Sequence[Sequence[float]]", quantized.astype(np.float32) * scales[:, None])
    )
    original = unit_rows(cast("Sequence[Sequence[float]]", matrix))
    sims = np.clip((original * rebuilt).sum(axis=1), -1.0, 1.0)
    return {
        "min": round(float(sims.min()), 6),
        "mean": round(float(sims.mean()), 6),
        "p5": round(float(np.quantile(sims, 0.05)), 6),
        "n": len(sims),
    }


def residual_bands(
    chunk_vectors: Sequence[Sequence[float]],
    prototypes: Sequence[Sequence[float]],
) -> dict[str, float | int]:
    """Per-chunk best-concept cosine: bands plus PROPOSED tau shares.

    The residual is the BEST any stored concept explains a chunk — the
    exhaustiveness radar applied to the textbook graph. Shares count
    chunks at or above each tau; they are PROPOSED, not gates.
    """
    out: dict[str, float | int] = {"n": 0}
    for tau in PROPOSED_TAUS:
        out[_tau_key(tau)] = 0.0
    if not chunk_vectors or not prototypes:
        out.update(percentile_bands([]))
        return out
    best = max_cos_by_id(dict(enumerate(chunk_vectors)), prototypes)
    values = [best[index] for index in sorted(best)]
    arr = np.asarray(values, dtype=np.float64)
    out["n"] = len(values)
    out.update(percentile_bands(values))
    for tau in PROPOSED_TAUS:
        out[_tau_key(tau)] = round(float((arr >= tau).sum()) / len(values), 6)
    return out


def first_mention_counts(anchors: Sequence[tuple[Any, Any, int]]) -> list[int]:
    """Concepts first seen per section, in section order.

    Each anchor is (concept, section, chunk position). A concept counts
    once, in the section where its earliest anchor sits; sections order
    by their own earliest anchor. The result is the per-step rate series
    :func:`saturation_curve` reads.
    """
    first_concept: dict[Any, tuple[int, Any]] = {}
    section_first: dict[Any, int] = {}
    for concept, section, position in anchors:
        if concept not in first_concept or position < first_concept[concept][0]:
            first_concept[concept] = (position, section)
        if section not in section_first or position < section_first[section]:
            section_first[section] = position
    ordered = sorted(section_first, key=lambda section: section_first[section])
    counts = dict.fromkeys(ordered, 0)
    for _position, section in first_concept.values():
        counts[section] += 1
    return [counts[section] for section in ordered]


def saturation_curve(new_per_step: Sequence[int]) -> dict[str, float | bool | int | str]:
    """Plateau verdict over the per-step discovery rate (Ruling 5).

    ``new_per_step`` holds the concepts first mentioned in each section,
    in section order — the per-step rate series itself. The verdict
    reads only the trailing window of that series, never a cumulative
    sum: the cumulative slope was positive by construction (AM-1103).

    The window is ``max(SATURATION_WINDOW_MIN, ceil(SATURATION_WINDOW_SHARE
    * steps))``. A plateau needs three guards, all reported: the window
    must be full, the series must hold at least twice the window so the
    window is a trailing slice and not the whole story, and the window
    slope must sit at or under epsilon with the window mean rate under
    epsilon too — a flat rate that still lands concepts every step is
    discovery, not saturation. Epsilon is PROPOSED and never a gate.
    """
    steps = len(new_per_step)
    window = max(SATURATION_WINDOW_MIN, math.ceil(SATURATION_WINDOW_SHARE * steps))
    window_full = steps >= window
    min_steps_met = steps >= 2 * window
    tail = list(new_per_step[-window:]) if window_full else []
    slope = coverage_curve_slope(tail) if tail else 0.0
    mean_rate = (sum(tail) / len(tail)) if tail else 0.0
    plateau = bool(
        window_full
        and min_steps_met
        and slope <= SATURATION_EPSILON_SLOPE
        and mean_rate <= SATURATION_EPSILON_RATE
    )
    return {
        "window_slope": round(slope, 6),
        "window_mean_rate": round(mean_rate, 6),
        "window": window,
        "steps": steps,
        "window_full": window_full,
        "min_steps_met": min_steps_met,
        "plateau": plateau,
        "epsilon_slope": SATURATION_EPSILON_SLOPE,
        "epsilon_rate": SATURATION_EPSILON_RATE,
        "epsilon_status": "PROPOSED",
    }
