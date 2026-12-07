"""Claim-saturation estimators (the athena-claim-ops spec, op 1).

Pure math over incidence data: one claim-type cluster seen (or not) in
one document. The unit is the DOCUMENT. Three numbers drive the report:

  * Chao2 richness: the lower bound on true claim-type count
    (Chao & Colwell 2017, Eqs 2b and the bias-corrected form).
  * Good-Turing incidence coverage: the share of claim-type mass the
    corpus already shows (Chao & Colwell 2017, Eqs 7d/7e — the
    incidence form, NOT the abundance ``1 - f1/n`` form; claims have
    no natural rare/abundant split).
  * The verdict rule: saturated when coverage >= 0.90 and enough
    documents exist; honest refusal below the thin-data floor.

Raw new-claim counts are NEVER a gate (Heaps: type counts never
plateau in natural text). Coverage is the only gate.

Determinism: the bootstrap uses a seeded PRNG (seed 42, a code
constant, like every determinism pin in this repo). No sampling
anywhere else.
"""

from __future__ import annotations

import random

# Code constants (determinism pins stay out of config.yaml, house rule).
BOOTSTRAP_DRAWS = 200
BOOTSTRAP_SEED = 42
COVERAGE_FLOOR = 0.90
MIN_UNITS = 20
TENTATIVE_UNITS = 50
SENSITIVITY_DELTAS: tuple[float, ...] = (-0.05, 0.05)


def chao2_estimate(k: int, q1: int, q2: int, t: int) -> float:
    """Chao2 lower bound on true claim-type richness.

    The classic form runs when Q2 > 0; the bias-corrected form (always
    defined) runs when Q2 = 0 (Chao & Colwell 2017, Eq. 2b family).
    """
    if q2 > 0:
        return k + (q1 * q1) / (2.0 * q2)
    if t <= 0:
        return float(k)
    return k + ((t - 1.0) / t) * (q1 * (q1 - 1)) / (2.0 * (q2 + 1))


def incidence_coverage(q1: int, q2: int, u: int, t: int) -> float:
    """Good-Turing incidence coverage (Chao & Colwell 2017, Eq. 7d/7e).

    ``u`` is the total (cluster, document) incidence count and ``t`` the
    unit (document) count. Q1 = 0 answers full coverage: no singleton
    claim type remains, so sampling has stopped finding new kinds.
    """
    if u <= 0:
        return 0.0
    if q1 == 0:
        return 1.0
    if q2 > 0:
        numerator = (t - 1.0) * q1
        denominator = numerator + 2.0 * q2
    else:
        numerator = (t - 1.0) * (q1 - 1.0)
        denominator = numerator + 2.0
    if denominator <= 0:
        return 1.0
    return 1.0 - (q1 / u) * (numerator / denominator)


def unseen_share(k: int, s_hat: float) -> float:
    """The Chao inequality lower bound on unseen claim-type mass."""
    if s_hat <= 0:
        return 0.0
    return max(0.0, 1.0 - k / s_hat)


def q_counts(per_cluster: list[int]) -> tuple[int, int]:
    """Q1 (clusters with exactly one incidence) and Q2 (exactly two)."""
    q1 = sum(1 for c in per_cluster if c == 1)
    q2 = sum(1 for c in per_cluster if c == 2)
    return q1, q2


def bootstrap_coverage_ci(
    cluster_doc_sets: list[frozenset[int]],
    n_docs: int,
    *,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """Percentile bootstrap CI for incidence coverage, seeded and fixed.

    Resampling is over DOCUMENTS — the unit the estimator assumes iid —
    never over clusters. ``cluster_doc_sets`` carries document INDICES
    per cluster. The percentile cut points are the fixed 2.5/97.5
    positions of the sorted sample (deterministic, no interpolation).
    """
    if n_docs <= 0:
        return (0.0, 0.0)
    rng = random.Random(seed)
    samples: list[float] = []
    for _ in range(draws):
        drawn = [rng.randrange(n_docs) for _ in range(n_docs)]
        per_cluster: list[int] = []
        for docs in cluster_doc_sets:
            count = sum(1 for i in drawn if i in docs)
            per_cluster.append(count)
        q1, q2 = q_counts(per_cluster)
        u = sum(per_cluster)
        samples.append(incidence_coverage(q1, q2, u, n_docs))
    samples.sort()
    low_index = int(0.025 * (draws - 1))
    high_index = int(0.975 * (draws - 1))
    return (samples[low_index], samples[high_index])


def scope_verdict(t: int, coverage: float) -> tuple[str, bool]:
    """The verdict word and the tentative flag for one scope.

    Below MIN_UNITS the op refuses to judge (honest thin-data failure).
    Between MIN_UNITS and TENTATIVE_UNITS the verdict carries a wide-CI
    warning. At or above TENTATIVE_UNITS the verdict is full strength.
    """
    if t < MIN_UNITS:
        return ("insufficient_data", False)
    saturated = coverage >= COVERAGE_FLOOR
    word = "saturated" if saturated else "still_yielding"
    return (word, t < TENTATIVE_UNITS)
