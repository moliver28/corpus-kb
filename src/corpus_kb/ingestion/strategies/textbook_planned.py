"""Planned textbook ingest: the ``textbook.plan_enabled`` assemble step.

The strategy parses its windows as always; this module replaces only
the annotate step when the flag is on. It joins page texts, builds the
block tree, labels roles, applies saved overrides, and then rebuilds
the flag-off block list: the same ``assign_sections`` and
``section_blocks`` pass over the same items, so each chunk keeps the
flag-off text under a one-line header that holds the block's toc path.
Each block maps to the plan node that owns its first page and carries
that node's toc path, role, and policy in metadata; only a ``skip``
block loses its text. Flag off, ``textbook.py`` runs its own code path
unchanged.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from ..base import TOKEN_BUDGET_CHARS, PlannedChunk
from .textbook_assemble import SectionBlock, assign_sections, plan_chunks, section_blocks
from .textbook_cover import pinned_budget
from .textbook_pack import page_units
from .textbook_pages import OutlineBookmark, PageItem
from .textbook_plan import (
    TextbookPlan,
    load_plan,
    make_plan,
    overrides_from,
    summary_dict,
)
from .textbook_roles import CANDIDATE_HEADINGS, label_roles
from .textbook_settings import TextbookSettings
from .textbook_toc import build_toc_tree, page_owner


def page_item_texts(items: Sequence[PageItem]) -> list[str]:
    """One joined text per page: index 0 holds page 1, in item order.

    Every parsed item with ``page == i + 1`` joins, in item order, into
    ``page_texts[i]``. Pages with no parsed item hold an empty string,
    so indexes stay aligned with the 1-based page numbers.
    """
    by_page: dict[int, list[str]] = defaultdict(list)
    for item in items:
        by_page[item.page].append(item.text)
    last = max(by_page, default=0)
    return ["\n".join(by_page.get(page, ())) for page in range(1, last + 1)]


def plan_bold_terms(items: Sequence[PageItem]) -> tuple[str, ...]:
    """The book's bold terms: casefold-deduped, first spelling wins.

    The items come in page order, so the tuple keeps the book's own
    first-seen order. A bold span that opens with an article is a piece
    of a sentence, never a term, so it never joins. A book whose parse
    set no bold terms yields ``()``.
    """
    seen: dict[str, str] = {}
    for item in items:
        for term in item.bold_terms:
            key = term.casefold()
            if key.startswith(("a ", "an ", "the ")):
                continue
            if key not in seen:
                seen[key] = term
    return tuple(seen.values())


def _annotated_blocks(
    plan: TextbookPlan, items: list[PageItem], bookmarks: list[OutlineBookmark]
) -> list[SectionBlock]:
    """The flag-off block list, annotated with plan metadata.

    Blocks come from the same ``assign_sections`` and
    ``section_blocks`` pass the flag-off path runs, in the same order
    with the same texts and char spans, so ``plan_chunks`` reproduces
    the flag-off chunk texts, each under its block's toc path header.
    Each block maps to the plan node that owns its first page (the
    deepest open block there). That node's path, role, and policy ride
    in the block fields, and only a block whose node is ``skip`` drops.
    A block with no owning node keeps its text and carries no plan
    metadata, so it gets no header either.
    """
    nodes = [row.node for row in plan.nodes]
    blocks: list[SectionBlock] = []
    for block in section_blocks(assign_sections(items, bookmarks)):
        index = page_owner(nodes, block.start_page)
        row = plan.nodes[index] if index is not None else None
        if row is not None and row.policy == "skip":
            continue
        blocks.append(
            SectionBlock(
                block.title,
                block.start_page,
                block.end_page,
                block.text,
                pages=block.pages,
                path=tuple(row.path) if row is not None else (),
                role=row.role if row is not None else None,
                policy=row.policy if row is not None else None,
            )
        )
    return blocks


def build_planned_chunks(
    items: list[PageItem],
    bookmarks: list[OutlineBookmark],
    title: str,
    digest: str,
    settings: TextbookSettings,
    warnings: list[str],
) -> tuple[str, list[PlannedChunk], TextbookPlan]:
    """The flag-on assemble step: plan the book, annotate its blocks.

    Returns ``(document_text, chunks, plan)``. The tree, the labels, and
    the overrides match the ``textbook plan`` preview exactly, so a saved
    plan applies on ingest with no re-derivation. Overrides load from
    ``<cache_dir>/plans/<digest>.json`` when one was saved there.
    """
    from .textbook import TEXTBOOK_STRATEGY_NAME

    page_texts = page_item_texts(items)
    nodes = build_toc_tree(bookmarks, page_texts, CANDIDATE_HEADINGS)
    labels = label_roles(nodes)
    saved = load_plan(Path(settings.cache_dir).expanduser(), digest)
    overrides = overrides_from(saved) if saved is not None else None
    base = make_plan(title, digest, page_texts, nodes, labels, overrides=overrides)
    budget = pinned_budget(base.nodes)
    plan = make_plan(
        title, digest, page_texts, nodes, labels, budget_tokens=budget, overrides=overrides
    )
    plan.bold_terms = plan_bold_terms(items)
    blocks = _annotated_blocks(plan, items, bookmarks)
    document_text, chunks = plan_chunks(
        blocks,
        TEXTBOOK_STRATEGY_NAME,
        TOKEN_BUDGET_CHARS,
        warnings,
        citations=settings.citations,
        units=page_units(items),
    )
    return document_text, chunks, plan


def planned_summary(outcomes_summary: dict[str, object], plan: TextbookPlan) -> dict[str, object]:
    """The envelope summary with the plan totals under the ``plan`` key."""
    body = dict(outcomes_summary)
    body["plan"] = summary_dict(plan)
    return body
