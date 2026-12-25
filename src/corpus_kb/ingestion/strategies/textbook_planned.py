"""Planned textbook ingest: the ``textbook.plan_enabled`` assemble step.

The strategy parses its windows as always; this module replaces only the
assemble step when the flag is on. It joins page texts, builds the block
tree, labels roles, applies saved overrides, and keeps the pieces of
every block whose policy is not ``skip``. Kept pieces become section
blocks that carry the toc path, role, and policy, so chunk metadata and
the pipeline stages can see the plan. Flag off, ``textbook.py`` runs its
own code path unchanged and the output stays byte-identical.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from ..base import TOKEN_BUDGET_CHARS, PlannedChunk
from .textbook_assemble import SectionBlock, append_item, plan_chunks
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
from .textbook_toc import attribute_pages, build_toc_tree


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


def _kept_blocks(plan: TextbookPlan, page_texts: list[str]) -> list[SectionBlock]:
    """One section block per run of kept pieces of one planned node.

    Pieces of ``skip`` nodes drop. Consecutive pieces of one node merge
    into one block that carries the node's title, toc path, role, and
    policy, so ``plan_chunks`` packs and splits them like any block.
    """
    nodes = [row.node for row in plan.nodes]
    blocks: list[SectionBlock] = []
    for piece in attribute_pages(nodes, page_texts):
        row = plan.nodes[piece.node]
        if row.policy == "skip":
            continue
        append_item(
            blocks,
            row.node.title,
            piece.text,
            piece.page,
            path=tuple(row.path),
            role=row.role,
            policy=row.policy,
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
    """The flag-on assemble step: plan the book, keep the non-skip blocks.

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
    plan = make_plan(title, digest, page_texts, nodes, labels, overrides=overrides)
    blocks = _kept_blocks(plan, page_texts)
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
