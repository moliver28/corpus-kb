"""Definition coverage per book (the precision-round gate).

The coverage dict counts the graph's ``Concept`` entities and the share
whose Key Terms line defined them. A plan with a glossary-carrying
``key_terms`` block and a body chunk that mentions the term reports
coverage 1.0; a term with no definition reports 0.0. ``book_coverage``
passes ``None`` through when the golden dump cannot open the file.
"""

from __future__ import annotations

from corpus_kb.eval.textbook_definition_eval import definition_coverage
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode

_GLOSS = "osmosis\nthe transport of water through a membrane\n"
_BODY = "Osmosis moves water across the membrane in every cell here."


def plan_row(path: list[str], role: str, policy: str, start: int, text: str) -> PlanNode:
    """One plan row over a fake block that holds its own text."""
    node = TocNode(path[-1], len(path) - 1, "bookmark", start, start, None, text)
    return PlanNode(node, path, role, 0.99, False, policy, 100, None)


def test_coverage_counts_defined_concepts() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [
            plan_row(["Chapter 1", "Key Terms"], "key_terms", "deep", 1, _GLOSS),
            plan_row(["Chapter 1", "1.1 Body"], "concept", "deep", 2, _BODY),
        ],
        (),
    )
    assert definition_coverage(plan) == {
        "concepts": 1,
        "defined": 1,
        "definition_coverage": 1.0,
    }


def test_coverage_zero_when_no_term_is_defined() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        2,
        "conservative",
        None,
        [
            plan_row(["Chapter 1", "Key Terms"], "key_terms", "deep", 1, "Diffusion is.\n"),
            plan_row(["Chapter 1", "1.1 Body"], "concept", "deep", 2, "Diffusion moves heat."),
        ],
        (),
    )
    row = definition_coverage(plan)
    assert row["concepts"] == 1 and row["defined"] == 0 and row["definition_coverage"] == 0.0


def test_coverage_zero_when_no_concepts_exist() -> None:
    plan = TextbookPlan(
        "Book",
        "sha",
        1,
        "conservative",
        None,
        [plan_row(["Chapter 1"], "concept", "deep", 1, "no terms here at all.")],
        (),
    )
    assert definition_coverage(plan) == {
        "concepts": 0,
        "defined": 0,
        "definition_coverage": 0.0,
    }


def test_book_coverage_reads_the_golden_dump(monkeypatch, tmp_path) -> None:
    from corpus_kb.eval import textbook_definition_eval as def_eval
    from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark

    opened = ("s" * 64, [OutlineBookmark("Chapter 1", 1, 0)], ["t"])
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.book_page_texts", lambda _: opened
    )
    row = def_eval.book_coverage(tmp_path / "b.pdf")
    assert row is not None and row["book"] == "b.pdf"
    assert set(row) == {"book", "concepts", "defined", "definition_coverage"}
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_golden_dump.book_page_texts", lambda _: None)
    assert def_eval.book_coverage(tmp_path / "b.pdf") is None


def test_main_prints_one_row_per_book(monkeypatch, tmp_path, capsys) -> None:
    import json

    from corpus_kb.eval import textbook_definition_eval as def_eval

    monkeypatch.setattr(def_eval, "book_coverage", lambda pdf: {"book": pdf.name})
    (tmp_path / "b.pdf").write_bytes(b"x")
    (tmp_path / "c.txt").write_text("not a book")
    assert def_eval.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == json.dumps({"book": "b.pdf"})
