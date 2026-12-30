"""The scoreboard rows on synthetic fixtures with known answers.

A four-block plan carries: two glosses in a deep key_terms block, one
gloss in a skipped key_terms block (the AM-1105 failure case), and two
mention anchors in other blocks. The reference holds one matched entry,
one unmatched entry, and one symbol headword, so every row's value is
computable by hand.
"""

from __future__ import annotations

from corpus_kb.eval.textbook_index_reference import FORMAT_VERSION, IndexEntry, IndexReference
from corpus_kb.eval.textbook_insight_eval import ChunkRow
from corpus_kb.eval.textbook_saturation_frame import ConceptEntity
from corpus_kb.eval.textbook_saturation_scoreboard import build_scoreboard
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow
from corpus_kb.ingestion.strategies.textbook_toc import TocNode


def _node(title: str, role: str, policy: str, path: list[str], text: str) -> PlanNode:
    row = TocNode(title, 1, "bookmark", 1, 2, None, text)
    return PlanNode(row, path, role, 1.0, False, policy, 10)


def _plan() -> TextbookPlan:
    return TextbookPlan(
        "Book",
        "sha-book",
        4,
        "conservative",
        None,
        [
            _node("Alpha", "concept", "deep", ["Book", "Alpha"], "alpha body"),
            _node(
                "KT1",
                "key_terms",
                "deep",
                ["Book", "KT1"],
                "alpha\nthe motion of particles\nbeta\nanother gloss",
            ),
            _node("KT2", "key_terms", "skip", ["Book", "KT2"], "gamma\nskipped gloss"),
            _node("BetaSec", "concept", "shallow", ["Book", "BetaSec"], "beta section"),
        ],
        (),
        [],
    )


def _reference() -> IndexReference:
    return IndexReference(
        format_version=FORMAT_VERSION,
        book_digest="sha-book",
        entries=(
            IndexEntry(key="alpha", raws=("Alpha",), pages=(1,), parent=None),
            IndexEntry(key="delta", raws=("delta",), pages=(5,), parent=None),
            IndexEntry(key="+fe", raws=("+Fe",), pages=(9, 10, 11), parent=None),
        ),
        crossref_count=1,
        crossrefs=("flux, see flow",),
        hygiene={
            "h1_continuation_merged": 0,
            "h1_join_rejected": 0,
            "h2_residue_repaired": 0,
            "h3_dividers_dropped": 0,
            "h4_boilerplate_dropped": 0,
            "h5_page_headers_dropped": 0,
        },
    )


def _concepts() -> list[ConceptEntity]:
    return [
        ConceptEntity("id-a", "alpha"),
        ConceptEntity("id-b", "beta"),
        ConceptEntity("id-g", "gamma"),
    ]


def _chunks() -> list[ChunkRow]:
    return [
        ChunkRow("c1", "alpha body", 1, 1, "Book / Alpha"),
        ChunkRow("c2", "beta section", 2, 2, "Book / BetaSec"),
        ChunkRow("c3", "gloss text", 1, 2, "Book / KT1"),
    ]


def _relations() -> list[RelationRow]:
    return [
        RelationRow("s1", "id-a", "MENTIONS", "c1"),
        RelationRow("s2", "id-g", "MENTIONS", "c2"),
        RelationRow("s3", "id-a", "MENTIONS", "cX"),
        RelationRow("s1", "s2", "DEPENDS_ON", "c1"),
    ]


VECTORS = {"c1": [1.0, 0.0], "c2": [0.6, 0.8]}
PROTOTYPES = {"alpha": [1.0, 0.0], "gamma": [0.6, 0.8]}
EMBEDDER = {"model": "test-model", "dimensions": 2}


def _scoreboard() -> dict:
    return build_scoreboard(
        _plan(),
        _chunks(),
        _relations(),
        _concepts(),
        VECTORS,
        reference=_reference(),
        prototypes=PROTOTYPES,
        embedder=EMBEDDER,
    )


def test_manifest_pins_table_budget_version_digest_and_roles() -> None:
    manifest = _scoreboard()["manifest"]
    assert manifest["scoreboard_version"] == "3"
    assert manifest["policy_table"] == "conservative"
    assert manifest["budget_tokens"] is None
    assert manifest["plan_version"] == "textbook-plan/1"
    assert manifest["book_digest"] == "sha-book"
    assert manifest["blocks_by_role"] == {"concept": 2, "key_terms": 2}
    assert manifest["block_policy_counts"] == {"deep": 2, "shallow": 1, "skip": 1}
    assert manifest["reference_digest_matches"] is True
    assert manifest["reason_code"] is None


def test_universe_merges_three_sources_with_provenance() -> None:
    universe = _scoreboard()["concept_universe"]
    assert universe["size"] == 5
    assert universe["by_source"] == {"index": 3, "key_terms": 3, "graph": 3}
    keys = [row["key"] for row in universe["concepts"]]
    assert keys == sorted(keys)
    alpha = next(row for row in universe["concepts"] if row["key"] == "alpha")
    assert alpha["sources"] == ["graph", "index", "key_terms"]
    assert alpha["raws"] == ["Alpha"]


def test_concept_recall_is_frame_qualified_with_the_audit() -> None:
    recall = _scoreboard()["concept_recall"]
    assert recall["label"] == "index+KeyTerms frame recall"
    assert recall["value"] == 0.5
    assert recall["index_entries"] == 3
    assert recall["matchable_entries"] == 2
    assert recall["matched"] == 1
    assert recall["artifacts_removed"] == 0
    assert recall["four_number"] is None
    assert recall["four_number_reason_code"] == "no_retained_v1_reference"
    assert recall["reference_hygiene"] == {
        "h1_continuation_merged": 0,
        "h1_join_rejected": 0,
        "h2_residue_repaired": 0,
        "h3_dividers_dropped": 0,
        "h4_boilerplate_dropped": 0,
        "h5_page_headers_dropped": 0,
    }
    assert recall["unmatched_causes"] == {
        "crossrefs": 1,
        "symbol_headwords": 1,
        "normalization_collisions": 0,
    }
    assert recall["unmatched_list"] == ["delta"]
    assert recall["unmatched_cause_by_key"] == {"delta": "unharvested"}
    assert recall["unmatched_cause_counts"] == {"unharvested": 1}
    assert recall["page_span"] == {
        "multi_page_entries": 1,
        "max": 3,
        "mean": round((1 + 1 + 3) / 3, 3),
    }


def test_encoding_recall_uses_the_minimal_test_and_reports_failures() -> None:
    encoding = _scoreboard()["encoding_recall"]
    assert encoding["encodable"] == 3
    assert encoding["encoded"] == 2
    assert abs(encoding["value"] - 2 / 3) < 1e-6
    assert encoding["mentioned_outside_gloss"] == 2
    assert encoding["skip_elsewhere_failures"] == ["gamma"]


def test_per_concept_rows_carry_the_gloss_and_failure_columns() -> None:
    concepts = _scoreboard()["concept_universe"]["concepts"]
    alpha = next(row for row in concepts if row["key"] == "alpha")
    gamma = next(row for row in concepts if row["key"] == "gamma")
    delta = next(row for row in concepts if row["key"] == "delta")
    assert alpha["gloss_block"] == 1
    assert alpha["encoded"] is True
    assert alpha["mentioned_outside_gloss"] is True
    assert gamma["gloss_block"] == 2
    assert gamma["encoded"] is False
    assert delta["encoded"] is None
    assert delta["mentioned_outside_gloss"] is None
    assert alpha["page_span"] == 1
    assert delta["page_span"] == 1
    assert gamma["page_span"] is None


def test_multi_spelling_slot_counts_once_in_the_denominator() -> None:
    reference = IndexReference(
        format_version=FORMAT_VERSION,
        book_digest="sha-book",
        entries=(
            IndexEntry(key="alpha", raws=("Alpha",), pages=(1,), parent=None),
            IndexEntry(key="delta", raws=("delta", "Delta"), pages=(5,), parent=None),
            IndexEntry(key="+fe", raws=("+Fe",), pages=(9, 10, 11), parent=None),
        ),
        crossref_count=1,
        crossrefs=("flux, see flow",),
        hygiene={"h1_continuation_merged": 1, "h5_page_headers_dropped": 2},
    )
    out = build_scoreboard(
        _plan(),
        _chunks(),
        _relations(),
        _concepts(),
        VECTORS,
        reference=reference,
        prototypes=PROTOTYPES,
        embedder=EMBEDDER,
    )
    recall = out["concept_recall"]
    assert recall["index_entries"] == 3
    assert recall["matchable_entries"] == 2
    assert recall["unmatched_causes"]["normalization_collisions"] == 1
    assert recall["artifacts_removed"] == 2
    assert recall["reference_hygiene"]["h1_continuation_merged"] == 1


def test_single_letter_headword_is_not_divider_junk() -> None:
    from corpus_kb.eval.textbook_saturation_recall import miss_cause

    assert miss_cause("p") == "single_letter"
    assert miss_cause("co2") == "unharvested"
    assert miss_cause("jenkins 2002") == "page_ref_residue"
    assert miss_cause("index") == "divider"
    assert miss_cause("this content") == "boilerplate"
    assert miss_cause("5 x") == "digit"
    assert miss_cause("a. cardiac") == "letter_dot"


def test_minimum_cover_is_mention_incidence_with_roles_pinned() -> None:
    cover = _scoreboard()["minimum_cover"]
    # Incidence v2: block 1 mentions alpha and beta; gamma lives only in
    # the skipped KT2 block, so the eligible blocks cover 2 concepts.
    assert cover["label"] == "minimum cover (mention-incidence v2, eligible roles pinned)"
    assert cover["concepts"] == 2
    assert cover["cover_size"] == 1
    assert cover["cover_blocks"] == [1]
    assert cover["counting_bound"] == 1
    assert cover["optimal"] is True
    assert cover["degeneracy_check"]["cover_size_with_index_eligible"] == 1


def test_precision_row_junk_classes_the_emitted_terms() -> None:
    precision = _scoreboard()["precision"]
    assert precision["emitted"] == 3
    assert precision["value"] == 0.0
    assert precision["status"] == "PROPOSED"
    assert precision["junk_by_class"] == {}


def test_precision_row_counts_junk_classes() -> None:
    concepts = [
        *_concepts(),
        ConceptEntity("id-x", "a cytokine that inhibits viral replication"),
    ]
    out = build_scoreboard(
        _plan(),
        _chunks(),
        _relations(),
        concepts,
        VECTORS,
        reference=_reference(),
        prototypes=PROTOTYPES,
        embedder=EMBEDDER,
    )
    assert out["precision"]["junk_by_class"] == {"article": 1}
    assert abs(out["precision"]["value"] - 1 / 4) < 1e-6


def test_completeness_curve_reports_milestones_and_unmatchable() -> None:
    curve = _scoreboard()["completeness_curve"]
    assert curve["matchable_concepts"] == 2
    assert curve["reading_order"] == {"blocks_to_95": 2, "blocks_to_99": 2, "blocks_to_100": 2}
    assert curve["greedy_best_first"] == {"blocks_to_95": 1, "blocks_to_99": 1, "blocks_to_100": 1}
    assert curve["unmatchable_no_gloss_block"] == 3
    assert curve["label"] == (
        "completeness per traversed block (matchable universe, mention-incidence v2)"
    )


def test_richness_is_record_only_with_counts_and_labels() -> None:
    richness = _scoreboard()["richness"]
    assert richness["n_concepts"] == 2
    assert richness["n_vectors"] == 2
    assert richness["p50"] == 1.0
    assert richness["status"] == "PROPOSED_UNCALIBRATED"
    assert richness["no_gate"] is True
    assert richness["not_recall"] is True
    assert richness["embedder_model"] == "test-model"


def test_coverage_by_mention_excludes_ineligible_and_skip_roles() -> None:
    from corpus_kb.eval.textbook_saturation_frame import build_universe, gloss_blocks
    from corpus_kb.eval.textbook_saturation_incidence import (
        COVER_INELIGIBLE_ROLES,
        coverage_by_mention,
    )

    plan = _plan()
    gloss = gloss_blocks(plan)
    universe = build_universe(plan, ["alpha", "beta", "gamma"], None)
    coverage = coverage_by_mention(plan, gloss, universe)
    assert set().union(*coverage.values()) == {"alpha", "beta"}
    bare = coverage_by_mention(plan, gloss, universe, ineligible=frozenset())
    assert set().union(*bare.values()) == {"alpha", "beta"}
    assert frozenset({"index", "front_matter", "appendix"}) == COVER_INELIGIBLE_ROLES


def test_rows_are_snapshot_stable() -> None:
    assert _scoreboard() == build_scoreboard(
        _plan(),
        _chunks(),
        _relations(),
        _concepts(),
        VECTORS,
        reference=_reference(),
        prototypes=PROTOTYPES,
        embedder=EMBEDDER,
    )


def test_no_plan_degrades_to_nulls_with_reason_codes() -> None:
    out = build_scoreboard(None, [], [], [], {})
    assert out["manifest"]["reason_code"] == "no_plan"
    assert out["manifest"]["policy_table"] is None
    recall = out["concept_recall"]
    assert recall["value"] is None
    assert recall["reason_code"] == "no_golden_book"
    assert out["encoding_recall"]["value"] is None
    assert out["encoding_recall"]["reason_code"] == "no_plan"
    assert out["minimum_cover"]["value"] is None
    assert out["precision"]["value"] is None
    assert out["precision"]["reason_code"] == "no_emitted_terms"
    assert out["completeness_curve"]["value"] is None
    assert out["richness"]["n_concepts"] == 0


def test_reference_without_plan_still_scores_recall() -> None:
    out = build_scoreboard(
        None, [], [], _concepts(), {}, reference=_reference(), prototypes={}, embedder={}
    )
    assert out["concept_recall"]["value"] == 0.5
    assert out["encoding_recall"]["reason_code"] == "no_plan"
    assert out["manifest"]["reference_digest_matches"] is None


def test_prototypes_come_from_the_runner_helper() -> None:
    from corpus_kb.eval.textbook_saturation_cover import concept_prototypes

    prototypes = concept_prototypes(VECTORS, [("alpha", "c1"), ("gamma", "c2")])
    scoreboard = build_scoreboard(
        _plan(),
        _chunks(),
        _relations(),
        _concepts(),
        VECTORS,
        reference=_reference(),
        prototypes=prototypes,
        embedder=EMBEDDER,
    )
    assert scoreboard["richness"]["n_concepts"] == 2
