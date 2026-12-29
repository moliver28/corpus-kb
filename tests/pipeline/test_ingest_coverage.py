"""The ingest-end saturation coverage block: rows, ledger, shares.

Hermetic: no database. The block rides every completed ingest envelope;
these tests pin the row set, the ledger attribution, the near-dup scan,
and the cohesion zeros on runs with no graph.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow
from corpus_kb.ingestion.strategies.textbook_toc import TocNode
from corpus_kb.tools.pipeline import coverage as coverage_module
from corpus_kb.tools.pipeline.coverage import (
    COMPRESSION_UNIT,
    NEAR_DUP_COSINE,
    _drop_ledger,
    _near_dup,
    _prompt_tokens,
    coverage_block,
)
from corpus_kb.utils.models import Chunk, Document, Relation

COVERAGE_ROWS = [
    "raw_word_count",
    "embedded_prompt_tokens",
    "compression_ratio",
    "compression_ratio_unit",
    "drop_ledger",
    "near_dup_share",
    "near_dup_sampled",
    "boilerplate_share",
    "linked_section_share",
    "component_count",
    "largest_component_share",
]


def plan_node(
    role: str, policy: str, review: bool = False, path: list[str] | None = None
) -> PlanNode:
    node = TocNode((path or ["Block"])[-1], 0, "bookmark", 1, 2, None, "x" * 40)
    return PlanNode(node, path or ["Block"], role, 0.95, review, policy, 10)


def tiny_plan(*nodes: PlanNode) -> TextbookPlan:
    return TextbookPlan("Book", "sha", 2, "conservative", None, list(nodes), ())


def doc(content: str = "one two three four") -> Document:
    return Document(path="book.pdf", source_type="text", content=content, size_bytes=len(content))


def chunk(chunk_id: str, text: str, embedding: list[float] | None = None) -> Chunk:
    return Chunk(
        document_id="d1",
        chunk_id=chunk_id,
        text=text,
        source_type="text",
        embedding=embedding,
        metadata={"toc_path": ["Chapter 1", "1.1 Water"]},
    )


def mention(section: str, concept: str, chunk_id: str) -> RelationRow:
    return RelationRow(section, concept, "MENTIONS", chunk_id)


def model_mention(section: str, concept: str, chunk_id: str) -> Relation:
    return Relation(
        relation_id=f"r-{section}-{concept}",
        source_entity_id=section,
        target_entity_id=concept,
        relation_type="MENTIONS",
        chunk_id=chunk_id,
    )


def test_prompt_tokens_reads_the_embed_receipt() -> None:
    meta = {"token_usage": {"embed": {"prompt_tokens": 399969}}}
    assert _prompt_tokens(meta) == 399969
    assert _prompt_tokens({"token_usage": {"embed": {}}}) is None
    assert _prompt_tokens({}) is None


def test_drop_ledger_buckets_come_straight_from_the_plan_rows() -> None:
    plan = tiny_plan(
        plan_node("exercises", "skip"),
        plan_node("index", "skip"),
        plan_node("concept", "skip"),
        plan_node("summary", "shallow", review=True),
        plan_node("concept", "deep"),
    )
    ledger = _drop_ledger(plan)
    assert list(ledger) == [
        "policy_drop_exercise",
        "policy_drop_index",
        "posterior_skip",
        "kept_for_review",
        "kept",
    ]
    assert ledger["policy_drop_exercise"] == {"exercises": 1}
    assert ledger["policy_drop_index"] == {"index": 1}
    assert ledger["posterior_skip"] == {"concept": 1}
    assert ledger["kept_for_review"] == {"summary": 1}
    assert ledger["kept"] == {"concept": 1}


def test_drop_ledger_without_a_plan_is_all_empty() -> None:
    ledger = _drop_ledger(None)
    assert list(ledger) == [
        "policy_drop_exercise",
        "policy_drop_index",
        "posterior_skip",
        "kept_for_review",
        "kept",
    ]
    assert all(roles == {} for roles in ledger.values())


def test_near_dup_counts_exact_twin_vectors() -> None:
    twin = [0.6, 0.8, 0.0]
    other = [1.0, 0.0, 0.0]
    share, sampled = _near_dup(
        [chunk("c1", "a", twin), chunk("c2", "b", twin), chunk("c3", "c", other)]
    )
    assert sampled is False
    assert abs(share - 2 / 3) < 1e-6


def test_near_dup_without_vectors_is_none() -> None:
    share, sampled = _near_dup([chunk("c1", "a"), chunk("c2", "b")])
    assert share is None and sampled is False


def test_near_dup_samples_past_the_all_pairs_cap(monkeypatch: Any) -> None:
    monkeypatch.setattr(coverage_module, "NEAR_DUP_ALL_PAIRS_MAX", 2)
    monkeypatch.setattr(coverage_module, "NEAR_DUP_SAMPLE", 2)
    twin = [0.6, 0.8, 0.0]
    other = [1.0, 0.0, 0.0]
    vectors = [chunk("c1", "a", twin), chunk("c2", "b", twin), chunk("c3", "c", other)]
    share, sampled = _near_dup(vectors)
    assert sampled is True
    # The seeded sample holds two of the three rows: the share is 0 or 1.
    assert share in (0.0, 1.0)


def test_coverage_zeros_when_no_graph_was_built() -> None:
    out = coverage_block(doc(), [chunk("c1", "a")], None, {}, [])
    assert list(out) == COVERAGE_ROWS
    assert out["linked_section_share"] == 0.0
    assert out["component_count"] == 0
    assert out["largest_component_share"] == 0.0
    assert out["near_dup_share"] is None
    assert out["near_dup_sampled"] is False
    assert out["embedded_prompt_tokens"] is None
    assert out["compression_ratio"] is None
    assert out["raw_word_count"] == 4
    assert out["compression_ratio_unit"] == COMPRESSION_UNIT
    assert out["drop_ledger"]["kept"] == {}


def test_coverage_block_reports_compression_and_graph() -> None:
    section_path = ["Chapter 1", "1.1 Water"]
    plan = tiny_plan(
        plan_node("concept", "deep", path=section_path),
        plan_node("exercises", "skip", path=["Chapter 1", "Exercises"]),
    )
    chunks = [
        chunk("c1", "a b c d e", [1.0, 0.0]),
        chunk("c2", "f g h i j", [0.0, 1.0]),
    ]
    relations = [
        model_mention("s1", "k1", "c1"),
        model_mention("s2", "k1", "c2"),
    ]
    meta = {"token_usage": {"embed": {"prompt_tokens": 20}}}
    out = coverage_block(doc("x " * 10), chunks, plan, meta, relations)
    assert list(out) == COVERAGE_ROWS
    assert out["raw_word_count"] == 10
    assert out["embedded_prompt_tokens"] == 20
    assert out["compression_ratio"] == 2.0
    # One section pair shares k1; the graph links both sections.
    assert out["linked_section_share"] == 1.0
    assert out["component_count"] == 1
    # Both sections resolve the deep plan row through their shared toc path.
    assert out["largest_component_share"] == 1.0
    assert out["drop_ledger"]["policy_drop_exercise"] == {"exercises": 1}
    assert out["near_dup_sampled"] is False


def test_near_dup_threshold_is_the_recorded_constant() -> None:
    assert NEAR_DUP_COSINE == 0.98
