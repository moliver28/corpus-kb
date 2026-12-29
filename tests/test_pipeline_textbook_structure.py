"""The structural graph stage: isolation, notes, and the no-plan exits.

``_stage_textbook_structure`` harvests terms from the plan's key_terms
blocks, builds the section/concept graph from the kept chunks, stores
entities and relations, and returns one honesty note. Any failure lands
in the stage error list; the ingest run never aborts.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode
from corpus_kb.tools.ingest_common import build_document
from corpus_kb.tools.pipeline.document import IngestDocument
from corpus_kb.tools.pipeline.textbook_structure import _stage_textbook_structure
from corpus_kb.utils.models import Chunk

_KEY_TERMS_TEXT = "Osmosis\nthe transport of water\nHomeostasis\nthe balance of conditions"


def plan_row(path: list[str], role: str, policy: str, text: str) -> PlanNode:
    """One plan node over a fake block."""
    title = path[-1]
    node = TocNode(title, len(path) - 1, "bookmark", 1, 2, None, text)
    return PlanNode(node, path, role, 0.99, False, policy, 100, None)


def section_plan() -> TextbookPlan:
    """Two deep teaching sections and one key_terms block."""
    return TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [
            plan_row(["Chapter 1", "1.1 Water"], "concept", "deep", "osmosis text"),
            plan_row(["Chapter 1", "1.2 Balance"], "concept", "deep", "homeostasis text"),
            plan_row(["Chapter 1", "Key Terms"], "key_terms", "deep", _KEY_TERMS_TEXT),
        ],
        (),
    )


def chunk(chunk_id: str, toc_path: list[str], text: str) -> Chunk:
    """One kept chunk whose metadata carries its plan path."""
    return Chunk(
        document_id="d1",
        text=text,
        source_type="text",
        chunk_id=chunk_id,
        heading_path=toc_path,
        metadata={"toc_path": list(toc_path), "section_role": "concept", "insight_policy": "deep"},
    )


def doc_with_plan(chunks: list[Chunk], plan: TextbookPlan | None = None) -> IngestDocument:
    """The canonical document for one planned ingest."""
    doc = IngestDocument(
        document=build_document("book.pdf", "text", " ".join(c.text for c in chunks)),
        text=" ".join(c.text for c in chunks),
        file_hash="h" * 64,
        source_type="text",
        path="book.pdf",
        chunks=chunks,
    )
    doc.textbook_plan = plan if plan is not None else section_plan()
    return doc


class RecordingSink:
    """IngestSink double: identity entity map, recorded relations."""

    def __init__(self) -> None:
        self.entities: list[Any] = []
        self.relations: list[Any] = []
        self.kwargs: dict[str, Any] = {}

    async def store_entities(self, entities: list[Any]) -> dict[str, str]:
        self.entities = entities
        return {e.entity_id: e.entity_id for e in entities}

    async def store_relations(self, relations: list[Any], **kwargs: Any) -> int:
        self.relations = relations
        self.kwargs = kwargs
        return len(relations)


class BoomSink:
    """IngestSink double whose store_entities always raises."""

    async def store_entities(self, entities: list[Any]) -> dict[str, str]:
        del entities
        raise RuntimeError("boom")

    async def store_relations(self, relations: list[Any], **kwargs: Any) -> int:
        del relations, kwargs
        return 0


async def test_stage_failure_is_isolated() -> None:
    errors: list[str] = []
    doc = doc_with_plan([chunk("c1", ["Chapter 1", "1.1 Water"], "Osmosis moves water.")])
    note, relations = await _stage_textbook_structure(BoomSink(), doc, "d1", {}, errors)
    assert note is None and relations == []
    assert errors[0].startswith("TextbookPlanError:")


async def test_stage_success_returns_the_note_and_stores() -> None:
    sink = RecordingSink()
    doc = doc_with_plan(
        [
            chunk("c1", ["Chapter 1", "1.1 Water"], "Osmosis moves water. Homeostasis is balance."),
            chunk("c2", ["Chapter 1", "1.2 Balance"], "Osmosis and homeostasis keep cells stable."),
        ]
    )
    errors: list[str] = []
    note, relations = await _stage_textbook_structure(sink, doc, "d1", {}, errors)
    assert note == "textbook_plan: 2 concepts, 4 mentions, 1 builds-on links, 0 forward references"
    assert len(relations) == 5
    assert errors == []
    types = {e.entity_type for e in sink.entities}
    assert types == {"Section", "Concept"}
    relation_types = sorted({r.relation_type for r in sink.relations})
    assert relation_types == ["DEPENDS_ON", "MENTIONS"]
    assert sink.kwargs["model_version"] is None


async def test_stage_without_a_plan_returns_none() -> None:
    sink = RecordingSink()
    doc = doc_with_plan([chunk("c1", ["Chapter 1", "1.1 Water"], "text")], plan=None)
    doc.textbook_plan = None
    errors: list[str] = []
    assert await _stage_textbook_structure(sink, doc, "d1", {}, errors) == (None, [])
    assert sink.entities == [] and errors == []


async def test_stage_policy_filter_keeps_eligible_relations_only(
    monkeypatch: Any,
) -> None:
    """The graph policy filter applies exactly as the extraction stage's."""
    from types import SimpleNamespace

    class _Ontology:
        def relation_is_graph_eligible(self, relation_type: str) -> bool:
            return relation_type == "DEPENDS_ON"

    fake_ic = SimpleNamespace(ontology=lambda config: _Ontology())
    monkeypatch.setattr("corpus_kb.tools.pipeline.textbook_structure._ic", lambda: fake_ic)
    sink = RecordingSink()
    doc = doc_with_plan(
        [
            chunk("c1", ["Chapter 1", "1.1 Water"], "Osmosis moves water. Homeostasis is balance."),
            chunk("c2", ["Chapter 1", "1.2 Balance"], "Osmosis and homeostasis keep cells stable."),
        ]
    )
    config = {"graph_policy": {"mode": "semantic_only"}, "graph": {"model_version": "v9"}}
    errors: list[str] = []
    note, relations = await _stage_textbook_structure(sink, doc, "d1", config, errors)
    assert note == "textbook_plan: 2 concepts, 4 mentions, 1 builds-on links, 0 forward references"
    assert len(relations) == 5
    assert [r.relation_type for r in sink.relations] == ["DEPENDS_ON"]
    assert sink.kwargs["model_version"] == "v9"


async def test_stage_without_key_terms_returns_none() -> None:
    sink = RecordingSink()
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "1.1 Water"], "concept", "deep", "plain text")],
        (),
    )
    doc = doc_with_plan([chunk("c1", ["Chapter 1", "1.1 Water"], "text")], plan=plan)
    errors: list[str] = []
    assert await _stage_textbook_structure(sink, doc, "d1", {}, errors) == (None, [])
    assert sink.entities == []


async def test_stage_without_terms_returns_none() -> None:
    sink = RecordingSink()
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "Key Terms"], "key_terms", "deep", "Key Terms\nno terms here")],
        (),
    )
    doc = doc_with_plan([chunk("c1", ["Chapter 1", "Key Terms"], "text")], plan=plan)
    errors: list[str] = []
    assert await _stage_textbook_structure(sink, doc, "d1", {}, errors) == (None, [])
    assert sink.entities == []


async def test_stage_skips_unmappable_chunks_but_keeps_the_rest() -> None:
    """Chunks with no toc path, or a path off the plan, never reach the graph."""
    sink = RecordingSink()
    planless = chunk("c0", ["no such path"], "Osmosis and homeostasis here.")
    del planless.metadata["toc_path"]
    mapped = chunk("c1", ["Chapter 1", "1.1 Water"], "Osmosis moves water. Homeostasis is balance.")
    stray = chunk("c9", ["Chapter 9", "9.9 Nope"], "Osmosis and homeostasis here too.")
    doc = doc_with_plan([planless, mapped, stray])
    errors: list[str] = []
    note, relations = await _stage_textbook_structure(sink, doc, "d1", {}, errors)
    assert note == "textbook_plan: 2 concepts, 2 mentions, 0 builds-on links, 0 forward references"
    assert len(relations) == 2


async def test_produce_folds_the_structural_note_into_stats(
    monkeypatch: Any,
) -> None:
    """The producing stages call the structural stage after extraction."""
    from corpus_kb.extraction import ExtractStats
    from corpus_kb.tools.pipeline import produce

    async def fake_store_and_embed(*args: Any) -> tuple[int, int, int, bool, None, dict[str, Any]]:
        return 0, 0, 0, False, None, {}

    async def fake_shadow(*args: Any) -> tuple[None, int, int, None]:
        return None, 0, 0, None

    async def fake_extract(*args: Any) -> tuple[list[Any], list[Any], str, ExtractStats]:
        return [], [], "regex", ExtractStats(backend="regex", notes=("extraction ran",))

    async def fake_atomize(*args: Any) -> dict[str, Any]:
        return {}

    sink = RecordingSink()
    doc = doc_with_plan(
        [
            chunk("c1", ["Chapter 1", "1.1 Water"], "Osmosis moves water. Homeostasis is balance."),
            chunk("c2", ["Chapter 1", "1.2 Balance"], "Osmosis and homeostasis keep cells stable."),
        ]
    )
    monkeypatch.setattr("corpus_kb.tools.ingest_common._raw_pool", lambda pool: None)
    monkeypatch.setattr(
        "corpus_kb.tools.ingest_common._stage_store_and_embed", fake_store_and_embed
    )
    monkeypatch.setattr(produce, "_prepare_chunks_for_store", lambda *args: None)
    monkeypatch.setattr(produce, "_stage_shadow_hierarchy", fake_shadow)
    monkeypatch.setattr(produce, "_stage_extract_entities", fake_extract)
    monkeypatch.setattr(produce, "_stage_atomize", fake_atomize)

    artifacts = await produce._produce_artifacts(sink, doc, {}, None, "tenant", "d1", [])

    assert artifacts.stats.notes[-1] == (
        "textbook_plan: 2 concepts, 4 mentions, 1 builds-on links, 0 forward references"
    )
    assert artifacts.stats.notes[0] == "extraction ran"
    assert len(artifacts.structural_relations) == 5


def test_merge_terms_adds_normalized_bold_terms() -> None:
    """Bold terms arrive stripped and casefolded; twins collapse."""
    from corpus_kb.tools.pipeline.textbook_structure import merge_terms

    merged = merge_terms(["osmosis"], ["  Saturated Fatty Acids ", "OSMOSIS", "  "])
    assert merged == ["osmosis", "saturated fatty acids"]


def test_merge_terms_caps_the_total_only_when_bold_terms_exist() -> None:
    """The 3000 cap binds the merged list; a no-bold book keeps its harvest."""
    from corpus_kb.tools.pipeline.textbook_structure import merge_terms

    harvested = [f"term {index:04d}" for index in range(3200)]
    merged = merge_terms(harvested, ["saturated fatty acids"])
    # Harvest-first: the over-cap drop hits bold-only terms, not harvest.
    assert merged == harvested[:3000]
    assert merge_terms(harvested, []) == harvested


def test_merge_terms_keeps_the_harvest_under_the_cap() -> None:
    """Harvested terms sort first; the bold term fills the last slot."""
    from corpus_kb.tools.pipeline.textbook_structure import merge_terms

    harvested = [f"term {index:04d}" for index in range(1499)]
    merged = merge_terms(harvested, ["saturated fatty acids"])
    assert merged[:1499] == harvested and merged[1499] == "saturated fatty acids"


async def test_stage_bold_terms_join_the_concepts() -> None:
    """A bold term found in a chunk becomes a Concept entity."""
    sink = RecordingSink()
    plan = section_plan()
    plan.bold_terms = ("Saturated fatty acids",)
    doc = doc_with_plan(
        [chunk("c1", ["Chapter 1", "1.1 Water"], "Saturated fatty acids store energy.")],
        plan=plan,
    )
    errors: list[str] = []
    note, relations = await _stage_textbook_structure(sink, doc, "d1", {}, errors)
    assert note is not None and errors == []
    concepts = {e.name for e in sink.entities if e.entity_type == "Concept"}
    assert "saturated fatty acids" in concepts
    assert any(r.relation_type == "MENTIONS" for r in relations)


async def test_stage_bold_terms_work_without_key_terms_blocks() -> None:
    """A plan with bold terms and no key_terms block still builds the graph."""
    sink = RecordingSink()
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "1.1 Water"], "concept", "deep", "plain text")],
        (),
    )
    plan.bold_terms = ("Saturated fatty acids",)
    doc = doc_with_plan(
        [chunk("c1", ["Chapter 1", "1.1 Water"], "Saturated fatty acids store energy.")],
        plan=plan,
    )
    errors: list[str] = []
    note, relations = await _stage_textbook_structure(sink, doc, "d1", {}, errors)
    assert note is not None and errors == []
    assert relations


async def test_stage_without_terms_and_without_bold_returns_none() -> None:
    """No harvested terms and no bold terms stays the honest no-op."""
    sink = RecordingSink()
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [plan_row(["Chapter 1", "1.1 Water"], "concept", "deep", "plain text")],
        (),
    )
    doc = doc_with_plan([chunk("c1", ["Chapter 1", "1.1 Water"], "text")], plan=plan)
    errors: list[str] = []
    assert await _stage_textbook_structure(sink, doc, "d1", {}, errors) == (None, [])
    assert sink.entities == []
