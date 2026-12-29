"""One book's plan build: block tree, roles, policies, page attribution.

``build_plan`` is the single eval-side builder over a book's bookmarks
and page texts, shared by the golden role eval and the saturation
runner. The optional ``budget_tokens`` applies the cover-first budget
demotion at build time, so a caller can score the demoted plan.
"""

from __future__ import annotations

from pathlib import Path

from corpus_kb.eval.textbook_index_reference import IndexReference, parse_index
from corpus_kb.ingestion.strategies.textbook_cover import pinned_budget
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan, make_plan
from corpus_kb.ingestion.strategies.textbook_roles import CANDIDATE_HEADINGS, label_roles
from corpus_kb.ingestion.strategies.textbook_toc import build_toc_tree


def build_plan(
    title: str,
    file_sha256: str,
    page_texts: list[str],
    bookmarks: list[OutlineBookmark],
    *,
    policy_name: str = "conservative",
    table: dict[str, str] | None = None,
    budget_tokens: int | None = None,
) -> TextbookPlan:
    """Build one book's plan: block tree, roles, policies, page attribution."""
    nodes = build_toc_tree(bookmarks, page_texts, CANDIDATE_HEADINGS)
    labels = label_roles(nodes)
    return make_plan(
        title,
        file_sha256,
        page_texts,
        nodes,
        labels,
        policy_name=policy_name,
        table=table,
        budget_tokens=budget_tokens,
    )


def demoted_plan_and_reference(
    pdf: Path, frozen_reference: IndexReference | None
) -> tuple[TextbookPlan | None, IndexReference | None]:
    """The rebuilt demoted plan and reference; one page read feeds both.

    The plan pins the gloss cover's deep spend, the same budget the
    ingest builds, so the scored plan matches the ingested plan. A book
    that does not open degrades both to None.
    """
    from corpus_kb.eval.textbook_plan_golden_dump import book_page_texts

    opened = book_page_texts(pdf)
    if opened is None:
        return None, frozen_reference
    sha, bookmarks, texts = opened
    base = build_plan(pdf.stem, sha, texts, bookmarks)
    if frozen_reference is None:
        frozen_reference = parse_index(bookmarks, texts, sha)
    budget = pinned_budget(base.nodes)
    if budget is not None:
        base = build_plan(pdf.stem, sha, texts, bookmarks, budget_tokens=budget)
    return base, frozen_reference
