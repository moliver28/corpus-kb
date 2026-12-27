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
* ``saturation_curve`` — the concept-discovery curve: distinct concepts
  accumulate over section order; the slope and the plateau verdict say
  whether new concepts still land at the book's end.

The math reuses the coding-research primitives (``exhaustiveness``) and
the int8 kernel's own quantizer (``kernels.arena_scan_int8``); this
module adds only the textbook wiring and never touches the database.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import accumulate
from typing import cast

import numpy as np

from corpus_kb.kernels.arena_scan_int8 import quantize_matrix
from corpus_kb.research.exhaustiveness import (
    coverage_curve_slope,
    max_cos_by_id,
    percentile_bands,
    plateau_detected,
    unit_rows,
)

#: The residual shares this round records as PROPOSED gates for later.
PROPOSED_TAUS = (0.30, 0.40, 0.50)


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


def saturation_curve(new_per_step: Sequence[int]) -> dict[str, float | bool | int]:
    """Slope and plateau verdict over the cumulative discovery curve.

    ``new_per_step`` holds the concepts first mentioned in each section,
    in section order. A flat slope means the book stopped teaching new
    concepts; a positive slope means discovery still ran at the end.
    """
    cumulative = list(accumulate(new_per_step))
    slope = coverage_curve_slope(cumulative)
    return {
        "slope": round(slope, 6),
        "plateau": plateau_detected(slope),
        "steps": len(cumulative),
    }
