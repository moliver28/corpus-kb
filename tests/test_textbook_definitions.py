"""Key Terms definitions kept on ``Concept`` entities.

``harvest_definitions`` returns the term-to-definition pairs the
gazetteer's two line shapes carry; ``build_structural_graph`` stores a
term's gloss in the concept entity's ``metadata`` (the slot storage
persists and graph reads surface). A term with no definition carries
none. The pairs round-trip through the entity's JSON form.
"""

from __future__ import annotations

from corpus_kb.ingestion.strategies.textbook_gazetteer import (
    harvest_definitions,
    harvest_terms,
)
from corpus_kb.ingestion.strategies.textbook_graph import (
    EXTRACTOR_ID,
    ChunkRef,
    build_structural_graph,
)
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode
from corpus_kb.utils.models import Entity

_TEXT = (
    "osmosis\nthe transport of water through a membrane\n"
    "Active Transport\nthe transport of molecules across membranes\n"
    "Homeostasis is the balance of conditions.\n"
    "Key Terms\nchapter\n"
)


def plan_row(path: list[str], role: str, policy: str, start: int) -> PlanNode:
    """One plan row over a fake block, the ``test_textbook_graph`` way."""
    node = TocNode(path[-1], len(path) - 1, "bookmark", start, start, None, "")
    return PlanNode(node, path, role, 0.99, False, policy, 100, None)


def test_harvest_definitions_glossary_and_inline_shapes() -> None:
    pairs = harvest_definitions([_TEXT])
    assert pairs == {
        "osmosis": "the transport of water through a membrane",
        "active transport": "the transport of molecules across membranes",
        "homeostasis": "the balance of conditions.",
    }
    assert harvest_terms([_TEXT]) == ["active transport", "homeostasis", "osmosis"]


def test_harvest_definitions_first_pair_wins_and_drops_stop_lines() -> None:
    first = "osmosis\nthe movement of water\n"
    second = "osmosis\nanother line that is longer than the term\n"
    assert harvest_definitions([first, second]) == {"osmosis": "the movement of water"}
    assert harvest_definitions(["Key Terms\nstructure block\n"]) == {}
    assert harvest_definitions(["Energy is.\n"]) == {}


def test_defined_concept_carries_the_definition() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "Key Terms"], "key_terms", "deep", 1)],
        (),
    )
    graph = build_structural_graph(
        "Book",
        "d1",
        plan,
        [ChunkRef("c1", 0, "Osmosis moves water. Homeostasis is balance.")],
        ["homeostasis", "osmosis"],
        definitions=harvest_definitions([_TEXT]),
    )
    concepts = {e.name: e for e in graph.entities if e.entity_type == "Concept"}
    assert concepts["osmosis"].metadata["definition"] == "the transport of water through a membrane"


def test_undefined_concept_carries_no_definition_key() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "1.1 Body"], "concept", "deep", 1)],
        (),
    )
    graph = build_structural_graph(
        "Book", "d1", plan, [ChunkRef("c1", 0, "Diffusion moves heat.")], ["diffusion"]
    )
    concept = next(e for e in graph.entities if e.entity_type == "Concept")
    assert "definition" not in concept.metadata
    assert concept.extractor_id == EXTRACTOR_ID


def test_definition_round_trips_through_entity_json() -> None:
    entity = Entity(
        name="osmosis",
        entity_type="Concept",
        source_type="text",
        metadata={"definition": "the transport of water through a membrane"},
    )
    restored = Entity.model_validate_json(entity.model_dump_json())
    assert restored.metadata["definition"] == "the transport of water through a membrane"
