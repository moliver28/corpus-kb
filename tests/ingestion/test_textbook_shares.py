"""The shared share math: section graph, components, boilerplate.

Hermetic: no database. The same numbers the eval loader computes must
come back from the module the ingest-end report reads.
"""

from __future__ import annotations

from types import SimpleNamespace

from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import (
    BOILERPLATE_MIN_CHUNKS,
    BOILERPLATE_MIN_SHARE,
    RelationRow,
    boilerplate_share,
    chunk_path_key,
    component_count,
    largest_component,
    section_graph,
)
from corpus_kb.ingestion.strategies.textbook_toc import TocNode


def chunk_row(chunk_id: str, path_key: str | None) -> SimpleNamespace:
    return SimpleNamespace(chunk_id=chunk_id, path_key=path_key)


def plan_row(title: str, start: int, policy: str = "deep") -> PlanNode:
    node = TocNode(title, 0, "bookmark", start, start + 1, None, "x" * 40)
    return PlanNode(node, [title], "concept", 0.99, False, policy, 10)


def plan(*rows: PlanNode) -> TextbookPlan:
    return TextbookPlan("Book", "sha", 10, "conservative", None, list(rows), ())


def test_relation_row_is_a_plain_frozen_value() -> None:
    row = RelationRow("s1", "c1", "MENTIONS", "k1")
    assert (row.source_id, row.target_id, row.relation_type, row.chunk_id) == (
        "s1",
        "c1",
        "MENTIONS",
        "k1",
    )
    assert RelationRow("s1", "c1", "MENTIONS", "k1") == row
    assert hash(RelationRow("s1", "c1", "MENTIONS", "k1")) == hash(row)


def test_chunk_path_key_joins_and_refuses_junk() -> None:
    assert chunk_path_key(["Chapter 1", "1.1 Water"]) == "Chapter 1 / 1.1 Water"
    assert chunk_path_key([]) is None
    assert chunk_path_key("not a list") is None
    assert chunk_path_key(None) is None


def test_section_graph_links_comentions_and_depends() -> None:
    chunks = [chunk_row("c1", "A"), chunk_row("c2", "B")]
    relations = [
        RelationRow("s1", "k1", "MENTIONS", "c1"),
        RelationRow("s2", "k1", "MENTIONS", "c2"),
        RelationRow("s2", "s1", "DEPENDS_ON", "c2"),
    ]
    neighbors, deep, violations, linked, paths, anchors = section_graph(
        chunks, relations, plan(plan_row("A", 1), plan_row("B", 2))
    )
    assert neighbors == {"s1": {"s2"}, "s2": {"s1"}}
    assert deep == {"s1", "s2"}
    assert violations == 0
    assert linked == 1.0
    # The concept row picks up the path of its mentioning chunk too.
    assert paths == {"s1": "A", "s2": "B", "k1": "A"}
    assert anchors == {"c1": "s1", "c2": "s2"}


def test_section_graph_counts_order_violations_and_drops_the_edge() -> None:
    chunks = [chunk_row("c1", "A"), chunk_row("c2", "B")]
    relations = [
        RelationRow("s1", "k1", "MENTIONS", "c1"),
        RelationRow("s2", "k1", "MENTIONS", "c2"),
        RelationRow("s2", "s1", "DEPENDS_ON", "c2"),
    ]
    # B (page 1) cannot build on A (page 2): the edge is a violation.
    neighbors, _deep, violations, linked, _paths, _anchors = section_graph(
        chunks, relations, plan(plan_row("A", 2), plan_row("B", 1))
    )
    assert violations == 1
    assert neighbors == {"s1": {"s2"}, "s2": {"s1"}}
    assert linked == 1.0


def test_components_three_islands() -> None:
    neighbors = {
        "a": {"b"},
        "b": {"a"},
        "c": set(),
        "d": {"e"},
        "e": {"d", "f"},
        "f": {"e"},
    }
    assert largest_component(neighbors) == 3
    assert component_count(neighbors) == 3


def test_components_empty_graph() -> None:
    assert largest_component({}) == 0
    assert component_count({}) == 0


def test_boilerplate_counts_repeated_lines_across_many_chunks() -> None:
    def one() -> SimpleNamespace:
        return SimpleNamespace(text="Chapter 1\nunique body words here\nChapter 1")

    chunks = [one() for _ in range(BOILERPLATE_MIN_CHUNKS)]
    share = boilerplate_share(chunks)
    assert share > 0.0
    assert share < 1.0
    # Below the floors the share is zero: one lone chunk repeats nothing.
    assert boilerplate_share([one()]) == 0.0


def test_boilerplate_floors_are_the_shared_constants() -> None:
    assert BOILERPLATE_MIN_CHUNKS == 5
    assert BOILERPLATE_MIN_SHARE == 0.03


def test_boilerplate_empty_chunks_are_zero() -> None:
    assert boilerplate_share([]) == 0.0
