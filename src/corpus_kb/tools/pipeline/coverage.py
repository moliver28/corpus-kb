"""The ingest-end saturation coverage block (2026-12-26 round).

One block of result rows on every completed ingest envelope: the run's
compression, drop ledger, duplicate share, and section-graph cohesion.
The share math (section graph, components, boilerplate) comes from
``ingestion.strategies.textbook_shares``, so the eval loader and this
report read one implementation. Record-only this round: no gate binds
to the block at ingest; the proposed thresholds live in the eval doc.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import numpy as np

from ...ingestion.strategies.textbook_plan import TextbookPlan
from ...ingestion.strategies.textbook_shares import (
    RelationRow,
    boilerplate_share,
    chunk_path_key,
    component_count,
    largest_component,
    section_graph,
)
from ...research.exhaustiveness import unit_rows
from ...utils.models import Chunk, Document, Relation

#: Two kept chunks count as near duplicates at this cosine or higher.
NEAR_DUP_COSINE = 0.98
#: All-pairs near-dup scan cap; a bigger index takes a seeded sample.
NEAR_DUP_ALL_PAIRS_MAX = 5000
#: Sample size when the kept-chunk count passes the cap.
NEAR_DUP_SAMPLE = 5000
#: Fixed sample seed, so the sampled share is reproducible run to run.
NEAR_DUP_SEED = 20261226
COMPRESSION_UNIT = "embed prompt tokens per raw word"
_DROP_REASON_ORDER = (
    "policy_drop_exercise",
    "policy_drop_index",
    "posterior_skip",
    "kept_for_review",
    "kept",
)


class _PathRow(NamedTuple):
    """A kept chunk as the section-graph math reads it."""

    chunk_id: str
    path_key: str | None


def _prompt_tokens(embed_meta: dict[str, Any]) -> int | None:
    """The embed prompt-token total, when the serving backend reported one."""
    usage = embed_meta.get("token_usage")
    if not isinstance(usage, dict):
        return None
    embed = usage.get("embed")
    if not isinstance(embed, dict):
        return None
    value = embed.get("prompt_tokens")
    return value if isinstance(value, int) else None


def _drop_ledger(plan: TextbookPlan | None) -> dict[str, dict[str, int]]:
    """Per-role drop attribution, straight off the plan rows.

    Each plan row lands in exactly one bucket: a skip names its policy
    reason (exercise, index, or posterior), a kept row names review or
    plain keep. No re-classification happens here.
    """
    ledger: dict[str, dict[str, int]] = {reason: {} for reason in _DROP_REASON_ORDER}
    if plan is None:
        return ledger
    for node in plan.nodes:
        if node.policy == "skip":
            if node.role == "exercises":
                reason = "policy_drop_exercise"
            elif node.role == "index":
                reason = "policy_drop_index"
            else:
                reason = "posterior_skip"
        elif node.review:
            reason = "kept_for_review"
        else:
            reason = "kept"
        roles = ledger[reason]
        roles[node.role] = roles.get(node.role, 0) + 1
    return {reason: dict(sorted(roles.items())) for reason, roles in ledger.items()}


def _near_dup(chunks: list[Chunk]) -> tuple[float | None, bool]:
    """The near-duplicate share over kept chunks that carry vectors.

    Exact float32 all-pairs up to the cap; past it, one seeded sample of
    the same size, and the caller sees ``near_dup_sampled``. Fewer than
    two vectors measure nothing, so the share is None, never zero.
    """
    vectors = [chunk.embedding for chunk in chunks if chunk.embedding]
    if len(vectors) < 2:
        return None, False
    sampled = False
    if len(vectors) > NEAR_DUP_ALL_PAIRS_MAX:
        picked = np.random.default_rng(NEAR_DUP_SEED).choice(
            len(vectors), size=NEAR_DUP_SAMPLE, replace=False
        )
        vectors = [vectors[int(i)] for i in picked]
        sampled = True
    matrix = unit_rows(vectors)
    sims = np.clip(matrix @ matrix.T, -1.0, 1.0)
    np.fill_diagonal(sims, -2.0)
    near = int((sims.max(axis=1) >= NEAR_DUP_COSINE).sum())
    return near / len(vectors), sampled


def _cohesion(
    chunks: list[Chunk], structural_relations: list[Relation], plan: TextbookPlan | None
) -> tuple[float, int, float]:
    """Linked share, component count, and largest component share.

    The same share math the eval loader calls, fed with the run's own
    structural edges. Zeros when the run built no graph.
    """
    if not structural_relations:
        return 0.0, 0, 0.0
    path_rows = [
        _PathRow(str(chunk.chunk_id), chunk_path_key(chunk.metadata.get("toc_path")))
        for chunk in chunks
    ]
    rel_rows = [
        RelationRow(
            relation.source_entity_id,
            relation.target_entity_id,
            relation.relation_type,
            relation.chunk_id,
        )
        for relation in structural_relations
    ]
    neighbors, deep_sections, _violations, linked, _paths, _anchors = section_graph(
        path_rows, rel_rows, plan
    )
    largest = largest_component(neighbors)
    largest_share = (largest / len(deep_sections)) if deep_sections else 0.0
    return linked, component_count(neighbors), largest_share


def coverage_block(
    document: Document,
    chunks: list[Chunk],
    textbook_plan: TextbookPlan | None,
    embed_meta: dict[str, Any],
    structural_relations: list[Relation],
) -> dict[str, Any]:
    """The ingest-end saturation report: compression, cohesion, duplicates.

    Always on. Values stay honest when a run has no plan or no vectors:
    the ledger is empty, the shares are 0.0, and the token fields are
    None when the serving backend reported no spend.
    """
    raw_words = len(document.content.split())
    tokens = _prompt_tokens(embed_meta)
    ratio = (tokens / raw_words) if tokens is not None and raw_words else None
    linked, components, largest_share = _cohesion(chunks, structural_relations, textbook_plan)
    near_share, near_sampled = _near_dup(chunks)
    return {
        "raw_word_count": raw_words,
        "embedded_prompt_tokens": tokens,
        "compression_ratio": round(ratio, 4) if ratio is not None else None,
        "compression_ratio_unit": COMPRESSION_UNIT,
        "drop_ledger": _drop_ledger(textbook_plan),
        "near_dup_share": round(near_share, 4) if near_share is not None else None,
        "near_dup_sampled": near_sampled,
        "boilerplate_share": round(boilerplate_share(chunks), 4),
        "linked_section_share": round(linked, 4),
        "component_count": components,
        "largest_component_share": round(largest_share, 4),
    }
