"""The gloss cover over a book plan: which blocks carry unique terms.

``gloss_cover`` runs the gazetteer's greedy minimum cover over all
block texts, with terms harvested from the Key Terms blocks (the same
source the structure stage reads). ``cover_spend`` prices that cover
the way the budget prices a plan: deep blocks only, two passes per
token. ``pinned_budget`` returns that spend, or None when no block
carries a gloss term, so a budget can hold the cover and demote the
zero-unique rest.

Pure stdlib and deterministic: the same blocks and terms always yield
the same cover and spend.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from corpus_kb.ingestion.strategies.textbook_gazetteer import cover_blocks, harvest_terms
from corpus_kb.ingestion.strategies.textbook_toc import TocNode

LLM_CALLS_PER_DEEP_CHUNK = 2


class _CoverRow(Protocol):
    """The plan-row shape the cover reads: text, role, policy, tokens."""

    node: TocNode
    role: str
    policy: str
    est_tokens: int


def gloss_cover(nodes: Sequence[_CoverRow]) -> frozenset[int]:
    """The greedy term cover over all block texts.

    Terms come from the Key Terms block texts, the same source the
    structure stage reads; the cover runs over every block's text.
    """
    term_texts = [n.node.text for n in nodes if n.role == "key_terms" and n.policy != "skip"]
    return cover_blocks([n.node.text for n in nodes], harvest_terms(term_texts))


def cover_spend(nodes: Sequence[_CoverRow], cover: frozenset[int] | None = None) -> int:
    """The gloss cover's deep-token spend: the smallest budget that
    keeps every cover block's policy, key_terms blocks included. Pass
    ``cover`` to reuse an already computed cover."""
    if cover is None:
        cover = gloss_cover(nodes)
    return sum(
        n.est_tokens * LLM_CALLS_PER_DEEP_CHUNK
        for position, n in enumerate(nodes)
        if position in cover and n.policy == "deep"
    )


def pinned_budget(nodes: Sequence[_CoverRow]) -> int | None:
    """The budget that keeps the gloss cover: its deep spend, or None
    when no block carries a gloss term. The cover is computed once and
    priced from it."""
    cover = gloss_cover(nodes)
    return cover_spend(nodes, cover) if cover else None
