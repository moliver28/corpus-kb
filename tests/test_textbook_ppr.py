"""The textbook graph walk: deterministic scores, byte identity, wiring.

The pure walk on a fixed five-section fixture always returns the same
scores and always terminates. The query-time boost returns the input
list object itself when the flag is off or the graph is empty — same
rows, same order. A fake gateway feeds fixture entity and relation
rows through the real ``boost_results``: the section the graph links
tightest overtakes the higher-fused but unlinked section.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from corpus_kb.research.textbook_ppr import (
    SectionGraph,
    boost,
    walk,
)
from corpus_kb.research.textbook_walk import boost_results
from corpus_kb.utils.models import SearchResult

FIVE = SectionGraph(
    sections=("s1", "s2", "s3", "s4", "s5"),
    mentions=(
        ("s1", "c1"),
        ("s2", "c1"),
        ("s2", "c2"),
        ("s3", "c2"),
        ("s4", "c4"),
        ("s5", "c5"),
    ),
    depends=(("s2", "s1"),),
)


def row(chunk: str, score: float, heading: list[str] | None, doc: str = "d1") -> SearchResult:
    """One fused search result with the stored field shapes."""
    return SearchResult(
        chunk_id=chunk,
        document_id=doc,
        text="body",
        score=score,
        source_type="text",
        heading_path=heading,
    )


class FakeGateway:
    """Canned entity and relation rows for one document."""

    def __init__(self, entities: list[dict[str, Any]], relations: list[dict[str, Any]]) -> None:
        self.entities = entities
        self.relations = relations
        self.calls: list[str] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append(sql)
        if "FROM entities" in sql:
            return self.entities
        return self.relations


def graph_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fixture rows: five sections, their concepts, mentions, one depends."""
    entities = []
    for section in ("s1", "s2", "s3", "s4", "s5"):
        entities.append(
            {
                "entity_id": section,
                "entity_type": "Section",
                "metadata": json.dumps({"toc_path": [f"Book / {section}"]}),
            }
        )
    for concept in ("c1", "c2", "c4", "c5"):
        entities.append(
            {"entity_id": concept, "entity_type": "Concept", "metadata": json.dumps({})}
        )
    relations = [
        {"relation_type": "MENTIONS", "source_entity_id": s, "target_entity_id": c}
        for s, c in FIVE.mentions
    ]
    relations.append(
        {"relation_type": "DEPENDS_ON", "source_entity_id": "s2", "target_entity_id": "s1"}
    )
    return entities, relations


def test_walk_is_deterministic_and_terminates() -> None:
    seeds = {"s1": 1.0, "s2": 0.5}
    first = walk(FIVE, seeds)
    second = walk(FIVE, seeds)
    assert first == second, "the same graph and seeds score the same"
    assert set(first) == set(FIVE.sections)
    assert max(first.values()) == 1.0, "the strongest section normalizes to one"
    assert all(0.0 <= score <= 1.0 for score in first.values())
    assert walk(FIVE, {"s1": 1.0}) == walk(FIVE, {"s1": 1.0}), "terminates and repeats"


def test_boost_lifts_linked_sections_and_keeps_unlinked_flat() -> None:
    id_by_path = {f"Book / {name}": name for name in FIVE.sections}
    fused = [
        ("Book / s4", 10.0),
        ("Book / s2", 9.0),
        ("Book / s1", 8.0),
        ("Book / not a section", 7.0),
    ]
    scored = boost(fused, FIVE, id_by_path)
    by_path = {path: score for (path, _score), score in zip(fused, scored, strict=True)}
    assert by_path["Book / not a section"] == 7.0, "a path outside the graph stays flat"
    assert by_path["Book / s2"] > 9.0, "the seeded hub lifts"
    assert by_path["Book / s1"] > 8.0, "the seeded prerequisite lifts"
    assert boost(fused, FIVE, id_by_path) == scored, "rescoring repeats exactly"


def test_flag_off_returns_the_same_object() -> None:
    rows = [row("c1", 3.0, ["Book", "s1"]), row("c2", 2.0, ["Book", "s2"])]
    out = asyncio.run(boost_results(FakeGateway(*graph_rows()), {}, rows, "t1"))
    assert [r.chunk_id for r in out] == [r.chunk_id for r in rows]
    assert [r.score for r in out] == [3.0, 2.0]


def test_empty_graph_returns_the_same_object() -> None:
    rows = [row("c1", 3.0, ["Book", "s1"])]
    gateway = FakeGateway([], [])
    out = asyncio.run(boost_results(gateway, {"textbook": {"plan_enabled": True}}, rows, "t1"))
    assert out[0].chunk_id == rows[0].chunk_id and out[0].score == 3.0
    assert gateway.calls, "the entity read still ran before the empty verdict"


def test_boost_rescores_and_reorders_through_the_real_wiring() -> None:
    gateway = FakeGateway(*graph_rows())
    rows = [
        row("chunk-unknown", 10.0, ["Book / not a section"]),
        row("chunk-hub", 9.0, ["Book / s2"]),
    ]
    out = asyncio.run(boost_results(gateway, {"textbook": {"plan_enabled": True}}, rows, "t1"))
    assert out is not rows, "a boosted run returns the reordered list"
    by_id = {r.chunk_id: r for r in out}
    assert by_id["chunk-unknown"].score == 10.0, "a path outside the graph keeps its score"
    assert by_id["chunk-hub"].score > 9.0, "the seeded hub section lifts"
    assert out[0].chunk_id == "chunk-hub", "the lifted hub ranks first"
    assert {r.chunk_id for r in out} == {"chunk-unknown", "chunk-hub"}, "no row lost"
    again = asyncio.run(boost_results(gateway, {"textbook": {"plan_enabled": True}}, rows, "t1"))
    assert [r.chunk_id for r in again] == [r.chunk_id for r in out], "the order repeats"
    assert len(gateway.calls) == 4, "one entity read and one relation read per run"


def test_walk_rejects_empty_graphs_and_dead_seeds() -> None:
    empty = SectionGraph((), (), ())
    assert walk(empty, {"s1": 1.0}) == {}
    assert walk(FIVE, {"nowhere": 1.0}) == {}
    assert walk(FIVE, {"s1": 0.0}) == {}, "a zero weight is no seed"
    assert boost([("nowhere", 5.0)], FIVE, {}) == [5.0], "no graph id keeps the score"


class _BrokenGateway(FakeGateway):
    """A gateway whose entity read explodes, for the degrade path."""

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        raise RuntimeError("the store is down")


def test_gateway_failure_degrades_to_the_untouched_rows() -> None:
    rows = [row("c1", 3.0, ["Book / s1"]), row("c2", 2.0, ["Book / s2"])]
    out = asyncio.run(
        boost_results(_BrokenGateway([], []), {"textbook": {"plan_enabled": True}}, rows, "t1")
    )
    assert [r.chunk_id for r in out] == [r.chunk_id for r in rows]
    assert [r.score for r in out] == [3.0, 2.0]


def test_metadata_tolerates_bad_json_and_non_dict() -> None:
    from corpus_kb.research.textbook_walk import _metadata_map

    assert _metadata_map("{not json") == {}
    assert _metadata_map(42) == {}
    assert _metadata_map('{"toc_path": ["A"]}') == {"toc_path": ["A"]}


def test_handler_row_shape_boosts_too() -> None:
    """The handler's rows carry ``doc_id``, not ``document_id``."""
    from uuid import uuid4

    from corpus_kb.domain.models import SearchResult as HandlerRow

    gateway = FakeGateway(*graph_rows())
    rows = [
        HandlerRow(
            chunk_id=uuid4(),
            text="x",
            score=10.0,
            source="text",
            doc_id=uuid4(),
            heading_path=["Book / not a section"],
        ),
        HandlerRow(
            chunk_id=uuid4(),
            text="x",
            score=9.0,
            source="text",
            doc_id=uuid4(),
            heading_path=["Book / s2"],
        ),
    ]
    out = asyncio.run(boost_results(gateway, {"textbook": {"plan_enabled": True}}, rows, "t1"))
    assert out[0].chunk_id == rows[1].chunk_id, "the linked hub lifts past the flat row"
    assert out[1].score == 10.0, "the flat row keeps its fused score"
