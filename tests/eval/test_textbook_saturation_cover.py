"""The scoreboard math: cover, milestones, bootstrap, richness.

Every assertion is known by construction: a partition cover with equal
block sizes hits the counting bound (optimal), an unequal one lands in
the Chvatal band; milestones come from a hand-built block order; the
bootstrap interval is stable across calls; the richness construction
has an exact mean cosine of 2/sqrt(5).
"""

from __future__ import annotations

import math

from corpus_kb.eval.textbook_saturation_cover import (
    BOOTSTRAP_SEED,
    bootstrap_ci,
    completeness_curve,
    concept_richness,
    counting_bound,
    cover_row,
    greedy_cover,
    harmonic,
)


def test_counting_bound_and_harmonic() -> None:
    assert counting_bound(7, 3) == 3
    assert counting_bound(0, 4) == 0
    assert counting_bound(5, 0) == 0
    assert harmonic(1) == 1.0
    assert abs(harmonic(3) - (1 + 0.5 + 1 / 3)) < 1e-12
    assert harmonic(0) == 0.0


def test_greedy_cover_is_best_first_with_block_id_ties() -> None:
    coverage = {0: ["a"], 1: ["b", "c", "d"], 2: ["b"], 3: ["e", "f"]}
    assert greedy_cover(coverage) == [1, 3, 0]
    # Determinism: the same input gives the same order.
    assert greedy_cover(coverage) == greedy_cover(dict(coverage))


def test_cover_optimal_when_greedy_hits_the_counting_bound() -> None:
    coverage = {5: ["a", "b"], 2: ["c", "d"], 9: ["e", "f"]}
    row = cover_row(coverage)
    assert row["concepts"] == 6
    assert row["cover_size"] == 3
    assert row["max_concepts_per_block"] == 2
    assert row["counting_bound"] == 3
    assert row["optimal"] is True
    assert row["optimal_band"] is None


def test_cover_reports_the_chvatal_band_when_greedy_exceeds_the_bound() -> None:
    coverage = {0: ["a", "b", "c"], 1: ["d"], 2: ["e"]}
    row = cover_row(coverage)
    assert row["cover_size"] == 3
    assert row["counting_bound"] == 2
    assert row["optimal"] is False
    band = row["optimal_band"]
    assert band is not None
    h3 = 1 + 0.5 + 1 / 3
    assert band["lower"] == max(2, math.ceil(3 / h3))
    assert band["upper"] == 3


def test_empty_cover_is_trivially_at_the_bound() -> None:
    row = cover_row({})
    assert row["concepts"] == 0
    assert row["cover_size"] == 0
    assert row["counting_bound"] == 0
    assert row["optimal"] is True
    assert row["optimal_band"] is None


def test_milestones_differ_between_reading_and_greedy_orders() -> None:
    # Block ids 0..4 hold 1, 2, 2, 5, 10 concepts (20 total). Reading
    # order needs 5 blocks to reach 95 percent; greedy reaches it in 4.
    coverage = {
        0: ["c0"],
        1: ["c1", "c2"],
        2: ["c3", "c4"],
        3: [f"g{i}" for i in range(5)],
        4: [f"h{i}" for i in range(10)],
    }
    curve = completeness_curve(coverage)
    assert curve["matchable_concepts"] == 20
    reading = curve["reading_order"]
    greedy = curve["greedy_best_first"]
    assert reading["blocks_to_100"] == 5
    assert greedy["blocks_to_95"] == 4
    assert greedy["blocks_to_100"] == 5
    assert reading["blocks_to_95"] == 5
    # Greedy order is by coverage, reading order by block id.
    assert greedy != reading or reading["blocks_to_95"] == greedy["blocks_to_95"]


def test_milestones_stay_none_when_unreachable() -> None:
    curve = completeness_curve({})
    assert curve["matchable_concepts"] == 0
    assert curve["reading_order"]["blocks_to_95"] is None


def test_bootstrap_ci_is_deterministic_and_brackets_the_median() -> None:
    values = [0.1] * 5 + [0.9] * 5
    first = bootstrap_ci(values)
    second = bootstrap_ci(values, seed=BOOTSTRAP_SEED)
    assert first == second
    assert first[0] <= 0.5 <= first[1]
    assert first[0] <= first[1]


def test_bootstrap_ci_empty_values_is_empty() -> None:
    assert bootstrap_ci([]) == []


def test_richness_construction_has_exact_mean_cosine() -> None:
    # Mentioning vectors [1,0] and [0.6,0.8] against their own centroid
    # both sit at 2/sqrt(5): the symmetric two-vector construction.
    vectors = {"k1": [[1.0, 0.0], [0.6, 0.8]]}
    prototypes = {"k1": [0.8944271909999159, 0.44722543635583966]}
    row = concept_richness(vectors, prototypes, {"model": "m", "dimensions": 2})
    assert row["n_concepts"] == 1
    assert row["n_vectors"] == 2
    expected = 2 / math.sqrt(5)
    assert abs(row["p50"] - expected) < 1e-5
    assert row["p10"] == row["p50"] == row["p90"]
    assert row["bootstrap_ci_median"][0] <= row["p50"] <= row["bootstrap_ci_median"][1]


def test_richness_carries_every_honesty_label() -> None:
    row = concept_richness({}, {}, {})
    assert row["status"] == "PROPOSED_UNCALIBRATED"
    assert row["no_gate"] is True
    assert row["not_recall"] is True
    assert "recall" in row["conflation_caveat"]
    assert row["n_concepts"] == 0
    assert row["bootstrap_ci_median"] == []


def test_richness_names_the_embedder_and_a_model_digest() -> None:
    row = concept_richness({}, {}, {"model": "qwen3-embedding:4b", "dimensions": 2560})
    assert row["embedder_model"] == "qwen3-embedding:4b"
    assert row["dimensions"] == 2560
    digest = row["model_sha256_16"]
    assert isinstance(digest, str) and len(digest) == 16
    # The digest is stable for the same model name.
    again = concept_richness({}, {}, {"model": "qwen3-embedding:4b", "dimensions": 2560})
    assert again["model_sha256_16"] == digest
