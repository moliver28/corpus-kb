"""Tests for the insight metrics (plan task 12). Hermetic: no database."""

from __future__ import annotations

import asyncio
import json

from corpus_kb.eval.textbook_insight_eval import (
    BOILERPLATE_MIN_CHUNKS,
    BOILERPLATE_MIN_SHARE,
    PROBE_KS,
    PROBE_MIN_CHARS,
    ChunkRow,
    InsightRows,
    ProbeHit,
    RelationRow,
    evaluate_insight,
    load_insight_rows,
    probe_query,
)
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode

METRIC_KEYS = [
    "chunks",
    "chunk_chars",
    "deep_chunks",
    "shallow_chunks",
    "concepts",
    "concept_mentions",
    "depends_on_edges",
    "sections",
    "linked_section_share",
    "largest_component_share",
    "builds_on_order_violations",
    "boilerplate_char_share",
    "probe_count",
    "probe_hit_at_5",
    "probe_hit_at_10",
    "related_sections_median",
    "related_sections_p25",
]


def plan_node(title: str, start: int, end: int, chars: int = 500, policy: str = "deep") -> PlanNode:
    node = TocNode(title, 0, "bookmark", start, end, None, "x" * chars)
    return PlanNode(node, [title], "concept", 0.99, False, policy, chars // 4)


def node_plan(*nodes: PlanNode) -> TextbookPlan:
    return TextbookPlan("Book", "sha", 10, "conservative", None, list(nodes), ())


def rows_one_node(node: PlanNode) -> InsightRows:
    return InsightRows([ChunkRow("c1", "body text " * 10, 21, 21, None)], [])


def rows_with_sections(
    sections: list[tuple[str, int]],
    shared: set[tuple[str, str]],
    depends: list[tuple[str, str, int, int]],
) -> InsightRows:
    chunks = [
        ChunkRow(f"c-{name}", f"body {name} " * 10, page, page, name) for name, page in sections
    ]
    relations = []
    for index, (left, right) in enumerate(sorted(shared)):
        relations.append(RelationRow(left, f"concept-{index}", "MENTIONS", f"c-{left}"))
        relations.append(RelationRow(right, f"concept-{index}", "MENTIONS", f"c-{right}"))
    for source, target, _source_page, _target_page in depends:
        relations.append(RelationRow(source, target, "DEPENDS_ON", f"c-{source}"))
    return InsightRows(chunks, relations)


def three_node_plan() -> TextbookPlan:
    return node_plan(plan_node("A", 5, 6), plan_node("B", 2, 3), plan_node("C", 3, 4))


async def no_probe(query: str, cut: int) -> list[ProbeHit]:
    return []


def test_metric_keys_in_plan_order() -> None:
    assert PROBE_MIN_CHARS == 1500 and PROBE_KS == (5, 10)
    assert BOILERPLATE_MIN_CHUNKS == 5 and BOILERPLATE_MIN_SHARE == 0.03
    out = asyncio.run(evaluate_insight(InsightRows([], []), None, no_probe))
    assert list(out) == METRIC_KEYS
    assert out["chunks"] == 0 and out["probe_count"] == 0 and out["sections"] == 0


def test_probe_query_strips_numbering_and_needs_two_words() -> None:
    assert probe_query(plan_node("3.2 Phases of Matter", 20, 24)) == "Phases of Matter"
    assert probe_query(plan_node("Index", 1, 1)) is None


def test_probe_hits_by_page_overlap() -> None:
    node = plan_node("3.2 Phases of Matter", start=20, end=24, chars=3000)
    assert probe_query(node) == "Phases of Matter"
    hits = [ProbeHit("x", 40, 41, None), ProbeHit("y", 24, 25, None)]
    out = asyncio.run(
        evaluate_insight(
            rows_one_node(node), node_plan(node), lambda q, k: asyncio.sleep(0, result=hits)
        )
    )
    assert (out["probe_count"], out["probe_hit_at_5"]) == (1, 1.0)
    assert out["probe_hit_at_10"] == 1.0
    assert out["related_sections_median"] == 0.0


def test_components_and_order_violations() -> None:
    rows = rows_with_sections(
        [("A", 1), ("B", 2), ("C", 3)], shared={("A", "B")}, depends=[("C", "A", 3, 5)]
    )
    out = asyncio.run(evaluate_insight(rows, three_node_plan(), no_probe))
    assert (out["largest_component_share"], out["builds_on_order_violations"]) == (2 / 3, 1)
    assert out["sections"] == 3 and out["concepts"] == 1 and out["depends_on_edges"] == 1
    assert out["probe_count"] == 0 and out["linked_section_share"] == 2 / 3


def test_valid_builds_on_edge_connects_sections() -> None:
    plan = node_plan(plan_node("A", 1, 2), plan_node("B", 3, 4), plan_node("D", 7, 8))
    rows = InsightRows(
        [
            ChunkRow("c-a", "alpha", 1, 1, "A"),
            ChunkRow("c-b", "beta", 3, 3, "B"),
            ChunkRow("c-d", "delta", 7, 7, "D"),
        ],
        [
            RelationRow("A", "concept-9", "MENTIONS", "c-a"),
            RelationRow("B", "concept-8", "MENTIONS", "c-b"),
            RelationRow("D", "A", "DEPENDS_ON", "c-d"),
        ],
    )
    out = asyncio.run(evaluate_insight(rows, plan, no_probe))
    assert (out["largest_component_share"], out["builds_on_order_violations"]) == (2 / 3, 0)
    assert out["linked_section_share"] == 2 / 3 and out["depends_on_edges"] == 1


def test_shallow_section_in_component_keeps_share_bounded() -> None:
    plan = node_plan(
        plan_node("A", 1, 2),
        plan_node("B", 3, 4),
        plan_node("S", 5, 6, policy="shallow"),
    )
    rows = rows_with_sections(
        [("A", 1), ("B", 3), ("S", 5)],
        shared={("A", "S"), ("B", "S")},
        depends=[],
    )
    out = asyncio.run(evaluate_insight(rows, plan, no_probe))
    assert out["sections"] == 3
    assert 0.0 <= out["largest_component_share"] <= 1.0
    assert out["largest_component_share"] == 1.0


def test_share_bounded_with_isolates_and_duplicate_relations() -> None:
    plan = node_plan(
        plan_node("A", 1, 2),
        plan_node("B", 3, 4),
        plan_node("S", 5, 6, policy="shallow"),
        plan_node("C", 7, 8),
        plan_node("D", 9, 10, policy="shallow"),
    )
    rows = InsightRows(
        [
            ChunkRow("c-a", "alpha", 1, 1, "A"),
            ChunkRow("c-b", "beta", 3, 3, "B"),
            ChunkRow("c-s", "sigma", 5, 5, "S"),
            ChunkRow("c-c", "gamma", 7, 7, "C"),
            ChunkRow("c-d", "delta", 9, 9, "D"),
        ],
        [
            RelationRow("A", "concept-1", "MENTIONS", "c-a"),
            RelationRow("A", "concept-1", "MENTIONS", "c-a"),
            RelationRow("B", "concept-1", "MENTIONS", "c-b"),
            RelationRow("B", "concept-1", "MENTIONS", "c-b"),
            RelationRow("S", "concept-1", "MENTIONS", "c-s"),
            RelationRow("A", "concept-2", "MENTIONS", "c-a"),
            RelationRow("B", "concept-2", "MENTIONS", "c-b"),
            RelationRow("C", "concept-3", "MENTIONS", "c-c"),
            RelationRow("D", "concept-4", "MENTIONS", "c-d"),
            RelationRow("B", "A", "DEPENDS_ON", "c-b"),
            RelationRow("B", "A", "DEPENDS_ON", "c-b"),
        ],
    )
    out = asyncio.run(evaluate_insight(rows, plan, no_probe))
    assert out["sections"] == 5 and out["depends_on_edges"] == 2
    assert out["builds_on_order_violations"] == 0
    assert out["linked_section_share"] == 3 / 5
    assert out["largest_component_share"] == 3 / 5
    assert 0.0 <= out["largest_component_share"] <= 1.0


def test_depends_on_anchor_binds_only_the_source_section() -> None:
    from corpus_kb.eval.textbook_insight_eval import _scan_relations

    rows = InsightRows(
        [
            ChunkRow("c-a", "alpha", 1, 1, "A"),
            ChunkRow("c-b", "beta", 3, 3, "B"),
        ],
        [
            RelationRow("A", "concept-1", "MENTIONS", "c-a"),
            RelationRow("B", "concept-2", "MENTIONS", "c-b"),
            RelationRow("B", "A", "DEPENDS_ON", "c-a"),
        ],
    )
    _, _, _, paths, _ = _scan_relations(rows)
    assert paths["A"] == "A"
    assert paths["B"] == "B", "the target section keeps its own chunk path"


def test_no_plan_zeroes_structural_metrics() -> None:
    rows = rows_with_sections([("A", 1)], set(), [])
    out = asyncio.run(evaluate_insight(rows, None, no_probe))
    assert out["chunks"] == 1 and out["deep_chunks"] == 1 and out["shallow_chunks"] == 0
    assert out["sections"] == 0 and out["concepts"] == 0 and out["depends_on_edges"] == 0
    assert out["largest_component_share"] == 0.0 and out["probe_count"] == 0


def test_shallow_chunks_count_by_path() -> None:
    plan = node_plan(plan_node("A", 1, 2, chars=3000), plan_node("B", 3, 4, policy="shallow"))
    rows = InsightRows(
        [
            ChunkRow("c-a", "text", 1, 1, "A"),
            ChunkRow("c-b", "text", 3, 3, "B"),
            ChunkRow("c-x", "text", 2, 2, None),
        ],
        [],
    )
    out = asyncio.run(evaluate_insight(rows, plan, no_probe))
    assert (out["deep_chunks"], out["shallow_chunks"]) == (2, 1)
    assert out["probe_count"] == 0


def test_boilerplate_counts_shared_lines() -> None:
    line = "repeated boilerplate line"
    chunks = [
        ChunkRow(f"c{number}", line + "\n" + f"unique tail {number:02d} padding", 1, 1, None)
        for number in range(10)
    ]
    out = asyncio.run(evaluate_insight(InsightRows(chunks, []), None, no_probe))
    total = 10 * (len(line) + 1 + len("unique tail 00 padding"))
    assert out["boilerplate_char_share"] == 10 * len(line) / total


def test_related_sections_via_shared_concepts() -> None:
    plan = node_plan(
        plan_node("Alpha Section", 1, 2, chars=3000),
        plan_node("Beta Section", 3, 4, chars=3000),
        plan_node("Gamma Section", 5, 6, chars=3000),
    )
    chunks = [
        ChunkRow("c-a", "alpha body text here", 1, 1, "Alpha Section"),
        ChunkRow("c-b", "beta body text here", 3, 3, "Beta Section"),
        ChunkRow("c-g", "gamma body text here", 5, 5, "Gamma Section"),
    ]
    relations = [
        RelationRow("Alpha Section", "concept-1", "MENTIONS", "c-a"),
        RelationRow("Beta Section", "concept-1", "MENTIONS", "c-b"),
        RelationRow("Gamma Section", "concept-2", "MENTIONS", "c-g"),
    ]

    async def probe(query: str, cut: int) -> list[ProbeHit]:
        name = query.split()[0]
        page = {"Alpha": 1, "Beta": 3, "Gamma": 5}[name]
        chunk = {"Alpha": "c-a", "Beta": "c-b", "Gamma": "c-z"}[name]
        return [ProbeHit(chunk, page, page, f"{name} Section")]

    out = asyncio.run(evaluate_insight(InsightRows(chunks, relations), plan, probe))
    assert out["probe_count"] == 3 and out["probe_hit_at_5"] == 1.0
    assert out["related_sections_median"] == 1.0
    assert out["related_sections_p25"] == 0
    assert out["concepts"] == 2 and out["sections"] == 3


class _FakeGateway:
    """The gateway seam: canned rows for the two statements."""

    def __init__(self, chunks: list[dict[str, object]], relations: list[dict[str, object]]) -> None:
        self.chunks = chunks
        self.relations = relations
        self.queries: list[str] = []

    async def fetch(self, sql: str, *params: str) -> list[dict[str, object]]:
        self.queries.append(sql)
        return self.chunks if "FROM chunks" in sql else self.relations


def test_load_insight_rows_reads_two_statements() -> None:
    gateway = _FakeGateway(
        [
            {
                "chunk_id": "c1",
                "text": "body",
                "metadata": json.dumps({"page_start": 21, "page_end": 22, "toc_path": ["A", "B"]}),
            },
            {"chunk_id": "c2", "text": "", "metadata": {}},
            {"chunk_id": "c3", "text": "x", "metadata": "not json"},
        ],
        [
            {
                "relation_type": "MENTIONS",
                "source_entity_id": "s1",
                "target_entity_id": "k1",
                "chunk_id": "c1",
            }
        ],
    )
    rows = asyncio.run(load_insight_rows(gateway, "t1", "d1"))
    assert len(gateway.queries) == 2
    assert "FROM chunks" in gateway.queries[0] and "FROM relations" in gateway.queries[1]
    assert rows.chunks[0] == ChunkRow("c1", "body", 21, 22, "A / B")
    assert rows.chunks[1] == ChunkRow("c2", "", 0, 0, None)
    assert rows.chunks[2] == ChunkRow("c3", "x", 0, 0, None)
    assert rows.relations == [RelationRow("s1", "k1", "MENTIONS", "c1")]
