"""The textbook saturation probes: int8 fidelity, residuals, the curve.

Hermetic: synthetic vectors only, no database, no model. Every research
function the 2026-12-26 round added is exercised here; the thresholds
the round proposes stay PROPOSED, so nothing here gates.
"""

from __future__ import annotations

from corpus_kb.eval.textbook_saturation_run import (
    _concept_prototypes,
    _first_mention_counts,
)
from corpus_kb.research.textbook_saturation import (
    PROPOSED_TAUS,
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


def test_saturation_curve_stopped_discovery_is_a_plateau() -> None:
    out = saturation_curve([9, 0, 0, 0])
    # The cumulative curve stops growing, so the slope is flat.
    assert out["slope"] == 0.0
    assert out["plateau"] is True
    assert out["steps"] == 4


def test_saturation_curve_steady_discovery_is_no_plateau() -> None:
    out = saturation_curve([1, 1, 1, 1])
    assert out["slope"] == 1.0
    assert out["plateau"] is False


def test_saturation_curve_needs_two_steps() -> None:
    out = saturation_curve([5])
    assert out["slope"] == 0.0
    assert out["plateau"] is True
    assert out["steps"] == 1


def test_concept_prototypes_average_their_anchor_chunks() -> None:
    vectors = {0: [1.0, 0.0], 1: [1.0, 0.0], 2: [0.0, 1.0]}
    relations = [
        ("k1", 0),
        ("k1", 1),
        ("k2", 2),
    ]
    prototypes = _concept_prototypes(vectors, relations)
    assert len(prototypes) == 2
    k1 = prototypes["k1"]
    assert abs(k1[0] - 1.0) < 1e-6 and abs(k1[1]) < 1e-6
    assert prototypes["k2"][1] > 0.9


def test_concept_prototypes_skip_unseen_chunks() -> None:
    vectors = {0: [1.0, 0.0]}
    out = _concept_prototypes(vectors, [("k1", 7)])
    assert out == {}


def test_first_mention_counts_order_sections_by_first_appearance() -> None:
    anchors = [
        ("c1", "sA", 0),
        ("c2", "sB", 2),
        ("c3", "sA", 1),
    ]
    counts = _first_mention_counts(anchors)
    assert counts == [2, 1]


def test_first_mention_counts_empty() -> None:
    assert _first_mention_counts([]) == []
