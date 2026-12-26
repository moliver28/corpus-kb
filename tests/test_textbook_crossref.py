"""In-text cross references as the second ``DEPENDS_ON`` evidence lane.

``scan_crossrefs`` maps references like ``see Section 1.1`` onto plan
nodes by their title numbering; a backward pair becomes a candidate,
a forward reference and an unmapped number become counts. A match at
the start of a line is skipped (running heads sit on their own lines).
``build_structural_graph`` turns backward pairs into edges that rank
ahead of the first-mention lane, capped per section, deep ends only.
The flag-off path runs no crossref pass: no plan, no scan.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from corpus_kb.ingestion.strategies.textbook_crossref import scan_crossrefs
from corpus_kb.ingestion.strategies.textbook_graph import (
    MAX_DEPENDS_ON_PER_SECTION,
    ChunkRef,
    build_structural_graph,
)
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode


def plan_row(path: list[str], start: int, policy: str = "deep") -> PlanNode:
    """One plan row over a fake block, the ``test_textbook_graph`` way."""
    node = TocNode(path[-1], len(path) - 1, "bookmark", start, start, None, "")
    return PlanNode(node, path, "concept", 0.99, False, policy, 100, None)


def four_chapter_plan() -> TextbookPlan:
    """Two chapters, two sections in the first, one section in the second."""
    return TextbookPlan(
        "Book",
        "sha",
        30,
        "conservative",
        None,
        [
            plan_row(["Chapter 1. Cells"], 1),
            plan_row(["Chapter 1. Cells", "1.1 Membranes"], 2),
            plan_row(["Chapter 1. Cells", "1.2 Energy"], 10),
            plan_row(["Chapter 2. Growth"], 11),
        ],
        (),
    )


def test_scan_maps_a_backward_reference_and_counts_stats() -> None:
    plan = four_chapter_plan()
    refs = [ChunkRef("c1", 2, "The cell works as told in Chapter 1. Then see Section 1.1 now.")]
    found = scan_crossrefs(plan, refs)
    assert found.backward == {2: (0, 1)}
    assert (found.forward, found.unmapped) == (0, 0)


def test_scan_skips_line_start_matches_and_unmapped_numbers() -> None:
    plan = four_chapter_plan()
    body = "Chapter 1. Cells\nA running head names no sentence.\n"
    refs = [ChunkRef("c1", 2, body), ChunkRef("c2", 2, "It defers to Section 9.9 there.")]
    found = scan_crossrefs(plan, refs)
    assert found.backward == {} and (found.forward, found.unmapped) == (0, 1)


def test_scan_counts_a_forward_reference_and_dedupes() -> None:
    plan = four_chapter_plan()
    refs = [
        ChunkRef("c1", 1, "Energy comes in Section 1.2 later on."),
        ChunkRef("c2", 1, "More on Section 1.2 appears here too."),
    ]
    found = scan_crossrefs(plan, refs)
    assert found.backward == {} and found.forward == 1


def test_bare_section_number_names_the_chapter() -> None:
    plan = four_chapter_plan()
    refs = [ChunkRef("c1", 2, "Growth builds on Section 2 material.")]
    found = scan_crossrefs(plan, refs)
    assert found.backward == {} and found.forward == 1


def test_crossref_edge_ranks_first_and_carries_its_signal() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        12,
        "conservative",
        None,
        [
            plan_row(["Chapter 1. Cells"], 1),
            plan_row(["Chapter 1. Cells", "1.1 Membranes"], 2),
            plan_row(["Chapter 1. Cells", "1.2 Energy"], 3),
            plan_row(["Chapter 1. Cells", "1.3 Late"], 10),
        ],
        (),
    )
    refs = [
        ChunkRef("memb", 1, "membranes hold water."),
        ChunkRef("energy", 2, "alpha beta gamma"),
        ChunkRef("late", 3, "alpha beta gamma; see Section 1.1 for membranes."),
    ]
    graph = build_structural_graph("Book", "d1", plan, refs, ["alpha", "beta", "gamma"])
    edges = [r for r in graph.relations if r.relation_type == "DEPENDS_ON"]
    assert len(edges) == 2
    assert edges[0].metadata["signal"] == "cross_reference"
    assert edges[0].weight == 1.0 and edges[0].chunk_id == "late"
    assert edges[0].metadata["shared_concepts"] == 0
    assert edges[1].metadata["signal"] == "first_mention_order"
    assert edges[1].metadata["shared_concepts"] == 3
    assert graph.forward_refs == 0


def test_cap_spans_both_lanes_and_crossrefs_rank_ahead() -> None:
    rows = [plan_row(["Chapter 1. Cells", f"1.{index} T{index}"], index) for index in range(1, 7)]
    rows.append(plan_row(["Chapter 1. Cells", "1.7 Donor"], 8))
    rows.append(plan_row(["Chapter 2. Late"], 10))
    plan = TextbookPlan("Book", "sha", 12, "conservative", None, rows, ())
    refs = [ChunkRef(f"e{index}", index - 1, f"term {index} lives here.") for index in range(1, 7)]
    refs.append(ChunkRef("donor", 6, "shared one and shared two start here."))
    refs.append(
        ChunkRef(
            "late",
            7,
            "shared one shared two; see Section 1.1 and Section 1.2"
            " and Section 1.3 and Section 1.4 and Section 1.5 and Section 1.6.",
        )
    )
    terms = [f"term {index}" for index in range(1, 7)] + ["shared one", "shared two"]
    graph = build_structural_graph("Book", "d1", plan, refs, terms)
    edges = [r for r in graph.relations if r.relation_type == "DEPENDS_ON"]
    assert len(edges) == MAX_DEPENDS_ON_PER_SECTION
    assert all(edge.metadata["signal"] == "cross_reference" for edge in edges)


def test_forward_refs_reported_and_shallow_sections_get_no_edges() -> None:
    rows = [
        plan_row(["Chapter 1. Cells"], 1),
        plan_row(["Chapter 1. Cells", "1.1 Membranes"], 2, "shallow"),
        plan_row(["Chapter 1. Cells", "1.2 Energy"], 10),
    ]
    plan = TextbookPlan("Book", "sha", 12, "conservative", None, rows, ())
    refs = [
        ChunkRef("shallow", 1, "alpha beta"),
        ChunkRef("late", 2, "alpha beta; see Section 1.1 for membranes."),
    ]
    graph = build_structural_graph("Book", "d1", plan, refs, ["alpha", "beta"])
    assert [r for r in graph.relations if r.relation_type == "DEPENDS_ON"] == []
    assert graph.forward_refs == 0  # the target is not later in page order


def test_appendix_reference_maps_by_letter_and_counts_forward() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        20,
        "conservative",
        None,
        [
            plan_row(["Chapter 1. Cells", "1.1 Cells"], 1),
            plan_row(["Appendix A. Glossary"], 15),
        ],
        (),
    )
    refs = [ChunkRef("a", 0, "The full list lives in Appendix A of this book.")]
    found = scan_crossrefs(plan, refs)
    assert found.backward == {} and found.forward == 1


def test_flag_off_runs_no_crossref_pass(tmp_path: Path) -> None:
    pytest.importorskip("pypdf")
    from test_textbook_planned import _book_pdf, build

    book = _book_pdf(tmp_path / "book.pdf", with_outline=True)
    plan = build(book, plan_enabled=False)
    assert plan.textbook_plan is None
    assert all("toc_path" not in chunk.metadata for chunk in plan.chunks)
