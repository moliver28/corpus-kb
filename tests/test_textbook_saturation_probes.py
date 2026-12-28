"""The textbook saturation probes: int8 fidelity, residuals, the curve.

Hermetic: synthetic vectors only, no database, no model. Every research
function the 2026-12-26 round added is exercised here; the thresholds
the round proposes stay PROPOSED, so nothing here gates.
"""

from __future__ import annotations

from corpus_kb.eval.textbook_saturation_cover import concept_prototypes
from corpus_kb.research.textbook_saturation import (
    PROPOSED_TAUS,
    first_mention_counts,
    int8_fidelity,
    residual_bands,
    saturation_curve,
)


def test_proposed_taus_are_the_rounds_candidates() -> None:
    assert PROPOSED_TAUS == (0.30, 0.40, 0.50)


def test_int8_fidelity_keeps_close_vectors_close() -> None:
    vectors = [[0.6, 0.8, 0.0], [0.6, 0.8, 0.0], [1.0, 0.0, 0.0]]
    out = int8_fidelity(vectors)
    assert out["n"] == 3
    assert out["min"] > 0.9
    assert out["mean"] > 0.9
    assert out["p5"] >= out["min"]


def test_int8_fidelity_zero_vector_stays_zero_not_nan() -> None:
    out = int8_fidelity([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
    assert out["n"] == 2
    assert out["min"] == 0.0


def test_int8_fidelity_empty_and_single() -> None:
    assert int8_fidelity([])["n"] == 0
    one = int8_fidelity([[0.3, 0.4, 0.0]])
    assert one["n"] == 1 and one["mean"] > 0.9


def test_residual_bands_split_explained_from_unexplained() -> None:
    chunks = [[1.0, 0.0], [0.0, 1.0]]
    prototypes = [[1.0, 0.0]]
    out = residual_bands(chunks, prototypes)
    assert out["n"] == 2
    assert out["p50"] == 0.5
    assert out["share_above_0_30"] == 0.5
    assert out["share_above_0_50"] == 0.5


def test_residual_bands_shares_drop_as_tau_rises() -> None:
    # Cosines against the prototype: 1.0, ~0.45, 0.0.
    chunks = [[1.0, 0.0], [0.45, 0.893], [0.0, 1.0]]
    prototypes = [[1.0, 0.0]]
    out = residual_bands(chunks, prototypes)
    assert abs(out["share_above_0_30"] - 2 / 3) < 1e-6
    assert abs(out["share_above_0_40"] - 2 / 3) < 1e-6
    assert abs(out["share_above_0_50"] - 1 / 3) < 1e-6


def test_residual_bands_empty_inputs_are_zero() -> None:
    empty = residual_bands([], [])
    assert empty["n"] == 0
    assert empty["p50"] == 0.0
    assert empty["share_above_0_30"] == 0.0
    assert residual_bands([[1.0, 0.0]], [])["n"] == 0


def test_saturation_curve_plateau_fires_on_a_stopped_rate_series() -> None:
    out = saturation_curve([2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2] + [0] * 20)
    # 32 steps: the trailing window of 10 is all zeros, so discovery
    # stopped; both guards hold.
    assert out["steps"] == 32
    assert out["window_full"] is True
    assert out["min_steps_met"] is True
    assert out["window_slope"] == 0.0
    assert out["window_mean_rate"] == 0.0
    assert out["plateau"] is True


def test_saturation_curve_positive_rate_is_no_plateau() -> None:
    steady = saturation_curve([1] * 40)
    # A flat rate of one concept per step still lands concepts: the
    # window slope is 0 but the mean rate is above epsilon.
    assert steady["window_slope"] == 0.0
    assert steady["window_mean_rate"] == 1.0
    assert steady["plateau"] is False
    growing = saturation_curve([1] * 35 + [2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    assert growing["window_slope"] > 0.0
    assert growing["plateau"] is False


def test_saturation_curve_guards_short_series() -> None:
    one = saturation_curve([5])
    assert one["steps"] == 1
    assert one["window"] == 10
    assert one["window_full"] is False
    assert one["min_steps_met"] is False
    assert one["plateau"] is False
    mid = saturation_curve([5] * 15)
    # The window is full but is the whole series: the minimum-steps
    # guard keeps the verdict off.
    assert mid["window_full"] is True
    assert mid["min_steps_met"] is False
    assert mid["plateau"] is False


def test_concept_prototypes_average_their_anchor_chunks() -> None:
    vectors = {0: [1.0, 0.0], 1: [1.0, 0.0], 2: [0.0, 1.0]}
    relations = [
        ("k1", 0),
        ("k1", 1),
        ("k2", 2),
    ]
    prototypes = concept_prototypes(vectors, relations)
    assert len(prototypes) == 2
    k1 = prototypes["k1"]
    assert abs(k1[0] - 1.0) < 1e-6 and abs(k1[1]) < 1e-6
    assert prototypes["k2"][1] > 0.9


def test_concept_prototypes_skip_unseen_chunks() -> None:
    vectors = {0: [1.0, 0.0]}
    out = concept_prototypes(vectors, [("k1", 7)])
    assert out == {}


def test_first_mention_counts_order_sections_by_first_appearance() -> None:
    anchors = [
        ("c1", "sA", 0),
        ("c2", "sB", 2),
        ("c3", "sA", 1),
    ]
    counts = first_mention_counts(anchors)
    assert counts == [2, 1]


def test_first_mention_counts_empty() -> None:
    assert first_mention_counts([]) == []
