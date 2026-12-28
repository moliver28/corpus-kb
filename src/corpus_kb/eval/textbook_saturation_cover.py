"""Minimum-cover, completeness-curve, bootstrap, and richness math.

The scoreboard's reusable math, numpy and stdlib only — no new
dependencies (Ruling 6). Three pieces:

* minimum cover — zero-dependency greedy set cover over plan blocks;
  the counting bound is ``ceil(concepts / max concepts-per-block)``
  (AM-1101: a counting lower bound, never an LP relaxation). Optimality
  is claimed only when greedy equals the bound; otherwise the report
  carries the Chvatal H(r_max) band on the true optimum.
* completeness-per-unit curve — milestones (blocks to 95/99/100
  percent) over two deterministic orders: reading order and greedy
  best-first with ties broken by block id (Ruling 5).
* bootstrap CI — percentile bootstrap with a pinned seed, resamples in
  a seeded random order (Guest/Namey/Chen 2020 pattern), so the interval
  is byte-stable across runs (Ruling 8(ii)).

Richness (Ruling 4) reads per-concept residual cosines through
``exhaustiveness.unit_rows`` / ``max_cos_by_id`` and reports bands,
counts, and the bootstrap CI, record-only.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from corpus_kb.research.exhaustiveness import max_cos_by_id, percentile_bands, unit_rows

__all__ = [
    "BOOTSTRAP_RESAMPLES",
    "BOOTSTRAP_SEED",
    "bootstrap_ci",
    "completeness_curve",
    "concept_prototypes",
    "concept_richness",
    "counting_bound",
    "cover_row",
    "greedy_cover",
    "harmonic",
]

#: The pinned bootstrap seed and resample count; the eval doc pins them too.
BOOTSTRAP_SEED = 20261227
BOOTSTRAP_RESAMPLES = 1000
#: Milestone thresholds, in percent, for the completeness curve.
MILESTONES = (95, 99, 100)


def concept_prototypes(
    vectors_by_id: Mapping[Any, Sequence[float]],
    mentions: Sequence[tuple[Any, Any]],
) -> dict[Any, list[float]]:
    """One centroid per concept: the mean of its mentioning chunk vectors.

    ``mentions`` holds (concept, chunk key) pairs. Anchors without a
    stored vector cannot feed a centroid and are skipped, so a concept
    with no vectors gets no prototype. Centroids normalize to unit
    length through ``exhaustiveness.unit_rows``.
    """
    groups: dict[Any, list[Sequence[float]]] = {}
    for concept, key in mentions:
        vector = vectors_by_id.get(key)
        if vector is not None:
            groups.setdefault(concept, []).append(vector)
    if not groups:
        return {}
    prototypes: dict[Any, list[float]] = {}
    for concept, group in groups.items():
        centroid = unit_rows(group).mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        prototypes[concept] = (centroid / norm if norm else centroid).tolist()
    return prototypes


def harmonic(n: int) -> float:
    """H(n) = 1 + 1/2 + ... + 1/n; 0 for n <= 0."""
    return sum(1.0 / i for i in range(1, n + 1))


def counting_bound(concepts: int, max_per_block: int) -> int:
    """The counting lower bound ceil(concepts / max per block); 0 when empty."""
    if concepts <= 0 or max_per_block <= 0:
        return 0
    return math.ceil(concepts / max_per_block)


def greedy_cover(coverage_by_block: Mapping[int, Sequence[str]]) -> list[int]:
    """Block ids in greedy best-first order, ties broken by block id.

    Each step takes the block that covers the most still-uncovered
    concepts; equal counts go to the smaller block id, so the order is
    deterministic. Empty blocks never join.
    """
    remaining: set[str] = {
        concept for concepts in coverage_by_block.values() for concept in concepts
    }
    chosen: list[int] = []
    while remaining:
        best = max(
            coverage_by_block,
            key=lambda block: (len(set(coverage_by_block[block]) & remaining), -block),
        )
        chosen.append(best)
        remaining -= set(coverage_by_block[best])
    return chosen


def cover_row(coverage_by_block: Mapping[int, Sequence[str]]) -> dict[str, object]:
    """The minimum-cover row: greedy size, counting bound, optimality band.

    The band follows Chvatal 1979: greedy_size <= H(r_max) * OPT, so the
    optimum sits in [max(counting bound, ceil(greedy / H)), greedy_size].
    ``optimal`` is true only when greedy equals the counting bound.
    """
    concepts = sorted({c for cs in coverage_by_block.values() for c in cs})
    order = greedy_cover(coverage_by_block)
    r_max = max((len(set(cs)) for cs in coverage_by_block.values()), default=0)
    bound = counting_bound(len(concepts), r_max)
    size = len(order)
    optimal = size == bound
    band: dict[str, int] | None = None
    if not optimal and size:
        h = harmonic(r_max)
        band = {"lower": max(bound, math.ceil(size / h)) if h else bound, "upper": size}
    return {
        "concepts": len(concepts),
        "cover_size": size,
        "cover_blocks": order,
        "max_concepts_per_block": r_max,
        "counting_bound": bound,
        "h_value": round(harmonic(r_max), 6) if r_max else None,
        "optimal": optimal,
        "optimal_band": band,
    }


def _milestones(
    coverage_by_block: Mapping[int, Sequence[str]], order: Sequence[int], total: int
) -> dict[str, int | None]:
    """Blocks needed to reach each milestone, integer math, deterministic."""
    out: dict[str, int | None] = {f"blocks_to_{name}": None for name in MILESTONES}
    covered = 0
    for steps, block in enumerate(order, start=1):
        covered += len(set(coverage_by_block.get(block, ())))
        for name in MILESTONES:
            key = f"blocks_to_{name}"
            if out[key] is None and covered * 100 >= name * total:
                out[key] = steps
    return out


def completeness_curve(coverage_by_block: Mapping[int, Sequence[str]]) -> dict[str, object]:
    """Milestones over reading order and greedy best-first order.

    Reading order sorts block ids ascending; greedy best-first reuses
    :func:`greedy_cover`. Both orders are deterministic (Ruling 5).
    """
    total = len({c for cs in coverage_by_block.values() for c in cs})
    reading = sorted(coverage_by_block)
    return {
        "matchable_concepts": total,
        "reading_order": _milestones(coverage_by_block, reading, total),
        "greedy_best_first": _milestones(coverage_by_block, greedy_cover(coverage_by_block), total),
    }


def bootstrap_ci(
    values: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> list[float]:
    """The 2.5/97.5 percentile band of the median, seeded and stable.

    The RNG is ``numpy.default_rng(seed)``; every resample draws indexes
    in that one stream, so the same values give the same interval.
    """
    arr = np.asarray(list(values), dtype=np.float64)
    if arr.size == 0:
        return []
    rng = np.random.default_rng(seed)
    stats = np.empty(resamples, dtype=np.float64)
    for index in range(resamples):
        draw = arr[rng.integers(0, arr.size, size=arr.size)]
        stats[index] = float(np.median(draw))
    return [float(np.quantile(stats, 0.025)), float(np.quantile(stats, 0.975))]


def concept_richness(
    mention_vectors: Mapping[str, Sequence[Sequence[float]]],
    prototypes: Mapping[str, Sequence[float]],
    embedder: Mapping[str, Any],
) -> dict[str, Any]:
    """Per-concept embedding residual, record-only (Ruling 4, all six labels).

    For each concept with a prototype, the residual is the cosine of each
    mentioning chunk's stored vector against that concept's own prototype
    (``max_cos_by_id`` over the one prototype). The per-concept value is
    the mean residual; the row reports bands over concepts, item counts,
    and the seeded bootstrap CI of the median. It is never a gate and
    never reads as recall.
    """
    per_concept: list[float] = []
    vectors_seen = 0
    for key in sorted(mention_vectors):
        prototype = prototypes.get(key)
        vectors = list(mention_vectors[key])
        if prototype is None or not vectors:
            continue
        best = max_cos_by_id(dict(enumerate(vectors)), [prototype])
        per_concept.append(float(np.mean([best[index] for index in sorted(best)])))
        vectors_seen += len(vectors)
    model = embedder.get("model")
    digest = hashlib.sha256(str(model).encode("utf-8")).hexdigest()[:16] if model else None
    ci = bootstrap_ci(per_concept)
    bands = percentile_bands(per_concept)
    return {
        "status": "PROPOSED_UNCALIBRATED",
        "embedder_model": model,
        "model_sha256_16": digest,
        "dimensions": embedder.get("dimensions"),
        "n_concepts": len(per_concept),
        "n_vectors": vectors_seen,
        "p10": round(bands["p10"], 6),
        "p50": round(bands["p50"], 6),
        "p90": round(bands["p90"], 6),
        "bootstrap_ci_median": [round(bound, 6) for bound in ci],
        "bootstrap_seed": BOOTSTRAP_SEED,
        "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
        "conflation_caveat": (
            "residuals mix noise, chunk length, and polysemy; they do not measure recall"
        ),
        "no_gate": True,
        "not_recall": True,
    }
