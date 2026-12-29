"""Definition coverage per golden book: concepts that carry a Key Terms gloss.

The precision-round gate wants the share of ``Concept`` entities with a
definition to sit at 0.50 or more, per book. This module builds the
book's plan the same way the role eval does, harvests the gazetteer's
term-to-definition pairs from the ``key_terms`` blocks, and runs the
structural graph over the kept blocks' own text. The concept set and
the coverage number come back in one dict. Plain functions, one
``main``, no I/O beyond the golden dump reader.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from corpus_kb.eval.textbook_plan_build import build_plan
from corpus_kb.ingestion.strategies.textbook_gazetteer import (
    harvest_definitions,
    harvest_terms,
)
from corpus_kb.ingestion.strategies.textbook_graph import ChunkRef, build_structural_graph
from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan


def definition_coverage(plan: TextbookPlan) -> dict[str, Any]:
    """The concept count, the defined count, and their share, for one plan."""
    term_texts = [
        row.node.text for row in plan.nodes if row.role == "key_terms" and row.policy != "skip"
    ]
    terms = harvest_terms(term_texts)
    gloss = harvest_definitions(term_texts)
    refs = [
        ChunkRef(f"n{index}", index, row.node.text)
        for index, row in enumerate(plan.nodes)
        if row.policy != "skip"
    ]
    graph = build_structural_graph(plan.title, "eval", plan, refs, terms, gloss=gloss)
    concepts = [e for e in graph.entities if e.entity_type == "Concept"]
    defined = sum(1 for entity in concepts if entity.metadata.get("definition"))
    share = (defined / len(concepts)) if concepts else 0.0
    return {"concepts": len(concepts), "defined": defined, "definition_coverage": round(share, 3)}


def book_coverage(pdf: Path) -> dict[str, Any] | None:
    """One golden book's coverage row, or None when the dump cannot read it."""
    from corpus_kb.eval.textbook_plan_golden_dump import book_page_texts

    opened = book_page_texts(pdf)
    if opened is None:
        return None
    sha, bookmarks, texts = opened
    return {
        "book": pdf.name,
        **definition_coverage(build_plan(pdf.stem, sha, texts, bookmarks)),
    }


def main(argv: list[str] | None = None) -> int:
    """Print one coverage row per golden book as JSON lines."""
    from corpus_kb.eval.golden_fetch import default_dir

    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0]).expanduser() if args else default_dir()
    for pdf in sorted(root.glob("*.pdf")):
        row = book_coverage(pdf)
        if row is not None:
            print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
