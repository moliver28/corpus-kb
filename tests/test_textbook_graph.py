"""The structural graph: sections, concepts, mentions, and builds-on links.

``build_structural_graph`` turns a plan plus the kept chunks into
``Section`` and ``Concept`` entities, one ``MENTIONS`` edge per section
and term, and ``DEPENDS_ON`` edges from a later deep section back to the
earlier deep sections where its terms first appear.
"""

from __future__ import annotations

from corpus_kb.ingestion.strategies.textbook_graph import (
    EXTRACTOR_ID,
    MAX_DEPENDS_ON_PER_SECTION,
    ChunkRef,
    build_structural_graph,
    section_name,
)
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode


def plan_row(path: list[str], role: str, policy: str, start: int, end: int) -> PlanNode:
    """One plan node over a fake block."""
    title = path[-1]
    node = TocNode(title, len(path) - 1, "bookmark", start, end, None, "")
    return PlanNode(node, path, role, 0.99, False, policy, 100, None)


def three_section_plan() -> TextbookPlan:
    """A parent chapter with two deep child sections."""
    return TextbookPlan(
        "Book",
        "sha",
        20,
        "conservative",
        None,
        [
            plan_row(["Chapter 1"], "concept", "deep", 1, 20),
            plan_row(["Chapter 1", "1.1 Cells"], "concept", "deep", 1, 10),
            plan_row(["Chapter 1", "1.2 Flow"], "concept", "deep", 11, 20),
        ],
        (),
    )


def test_section_name_joins_title_and_path() -> None:
    assert section_name("Book", ["Chapter 1", "1.1 Cells"]) == "Book / Chapter 1 / 1.1 Cells"


def test_graph_links_sections_through_shared_terms() -> None:
    plan = three_section_plan()
    graph = build_structural_graph(
        "Book",
        "d1",
        plan,
        [
            ChunkRef("c1", 1, "Osmosis is diffusion of water. Homeostasis is balance."),
            ChunkRef("c2", 2, "Osmosis and homeostasis keep cells stable."),
        ],
        ["homeostasis", "osmosis"],
    )
    assert (graph.concepts, graph.linked_sections) == (2, 2)
    mentions = [r for r in graph.relations if r.relation_type == "MENTIONS"]
    assert len(mentions) == 4 and {r.chunk_id for r in mentions} == {"c1", "c2"}
    builds_on = [r for r in graph.relations if r.relation_type == "DEPENDS_ON"]
    assert [(r.relation_type, r.metadata["shared_concepts"]) for r in builds_on] == [
        ("DEPENDS_ON", 2)
    ]
    edge = builds_on[0]
    assert edge.weight == 1.0 and edge.confidence == 1.0
    assert edge.extractor_id == EXTRACTOR_ID and edge.metadata["signal"] == "first_mention_order"
    assert edge.metadata["concept_names"] == ["homeostasis", "osmosis"]


def test_entities_carry_the_ontology_spellings_and_metadata() -> None:
    plan = three_section_plan()
    graph = build_structural_graph(
        "Book", "d1", plan, [ChunkRef("c1", 1, "Osmosis moves water.")], ["osmosis"]
    )
    sections = [e for e in graph.entities if e.entity_type == "Section"]
    concepts = [e for e in graph.entities if e.entity_type == "Concept"]
    assert [e.name for e in sections] == ["Book / Chapter 1 / 1.1 Cells"]
    assert [e.name for e in concepts] == ["osmosis"]
    assert all(e.extractor_id == EXTRACTOR_ID and e.source_document_id == "d1" for e in sections)
    assert sections[0].metadata["role"] == "concept"
    assert (sections[0].metadata["start_page"], sections[0].metadata["end_page"]) == (1, 10)
    assert sections[0].metadata["toc_path"] == ["Chapter 1", "1.1 Cells"]


def test_mentions_metadata_counts_chunks_with_the_term() -> None:
    plan = three_section_plan()
    graph = build_structural_graph(
        "Book",
        "d1",
        plan,
        [ChunkRef("c1", 1, "Osmosis moves water."), ChunkRef("c1b", 1, "Osmosis again.")],
        ["osmosis"],
    )
    mentions = [r for r in graph.relations if r.relation_type == "MENTIONS"]
    assert len(mentions) == 1
    assert mentions[0].metadata["chunks_with_term"] == 2
    assert mentions[0].metadata["source"] == "textbook_plan"
    assert mentions[0].chunk_id == "c1"


def test_depends_on_needs_two_shared_terms_and_stays_capped() -> None:
    assert count_depends_on(shared=1) == 0
    assert count_depends_on(shared=2, earlier_sections=9) == MAX_DEPENDS_ON_PER_SECTION


def count_depends_on(shared: int = 2, earlier_sections: int = 1) -> int:
    """One later deep section that shares ``shared`` terms with each of
    ``earlier_sections`` earlier deep sections."""
    rows = [
        plan_row(["Chapter 1", f"1.{index} Early"], "concept", "deep", index, index)
        for index in range(1, earlier_sections + 1)
    ]
    late = earlier_sections + 1
    rows.append(plan_row(["Chapter 2", "2.1 Late"], "concept", "deep", late, late))
    plan = TextbookPlan("Book", "sha", late + 1, "conservative", None, rows, ())
    terms: list[str] = []
    chunks: list[ChunkRef] = []
    for index in range(1, earlier_sections + 1):
        for rank in range(shared):
            term = f"term {index} {rank}"
            terms.append(term)
            chunks.append(ChunkRef(f"e{index}-{rank}", index - 1, f"{term} lives here."))
    chunks.append(ChunkRef("late", earlier_sections, " ".join(terms)))
    graph = build_structural_graph("Book", "d1", plan, chunks, terms)
    return graph.depends_on


def test_first_appearance_ignores_non_deep_nodes() -> None:
    rows = [
        plan_row(["Chapter 1", "1.0 Preview"], "concept", "shallow", 1, 1),
        plan_row(["Chapter 1", "1.1 Mid"], "concept", "deep", 2, 2),
        plan_row(["Chapter 1", "1.2 Late"], "concept", "deep", 3, 3),
    ]
    plan = TextbookPlan("Book", "sha", 4, "conservative", None, rows, ())
    chunks = [
        ChunkRef("c0", 0, "osmosis appears here first."),
        ChunkRef("c1", 1, "osmosis and diffusion appear."),
        ChunkRef("c2", 2, "osmosis and diffusion reappear."),
    ]
    graph = build_structural_graph("Book", "d1", plan, chunks, ["diffusion", "osmosis"])
    builds_on = [r for r in graph.relations if r.relation_type == "DEPENDS_ON"]
    assert len(builds_on) == 1
    # The first DEEP appearance of both terms is the middle section.
    assert builds_on[0].metadata["shared_concepts"] == 2


def test_depends_on_ranks_by_shared_count_then_node_order() -> None:
    rows = [
        plan_row(["Chapter 1", "1.1 Small"], "concept", "deep", 1, 1),
        plan_row(["Chapter 1", "1.2 Big"], "concept", "deep", 2, 2),
        plan_row(["Chapter 2", "2.1 Late"], "concept", "deep", 3, 3),
    ]
    plan = TextbookPlan("Book", "sha", 4, "conservative", None, rows, ())
    chunks = [
        ChunkRef("small", 0, "alpha beta gamma"),
        ChunkRef("big", 1, "delta epsilon"),
        ChunkRef("late", 2, "alpha beta gamma delta epsilon"),
    ]
    graph = build_structural_graph(
        "Book", "d1", plan, chunks, ["alpha", "beta", "gamma", "delta", "epsilon"]
    )
    builds_on = [r for r in graph.relations if r.relation_type == "DEPENDS_ON"]
    assert [r.metadata["shared_concepts"] for r in builds_on] == [3, 2]


def test_empty_chunks_give_an_empty_graph() -> None:
    plan = three_section_plan()
    graph = build_structural_graph("Book", "d1", plan, [], ["osmosis"])
    assert (graph.concepts, graph.depends_on, graph.linked_sections) == (0, 0, 0)
    assert graph.entities == [] and graph.relations == []


def test_out_of_range_node_refs_are_skipped() -> None:
    plan = three_section_plan()
    graph = build_structural_graph(
        "Book",
        "d1",
        plan,
        [ChunkRef("x", 99, "osmosis"), ChunkRef("neg", -1, "osmosis")],
        ["osmosis"],
    )
    assert graph.concepts == 0 and graph.entities == []
