"""The concept-saturation scoreboard over one plan run (2026-12-27).

One row per approved measure, each row carrying its gate finding: the
manifest pins the policy table and budget (AM-1102, Ruling 1); a
concept is encoded when its gloss block is traversed (Ruling 3,
AM-1105); the cover is greedy with the counting bound and Chvatal band
(AM-1101, Ruling 6); richness is record-only (Ruling 4). Reference
rows degrade to explicit nulls with a reason code, never zeros
(Ruling 7). Lists sort with explicit tiebreakers for snapshotting
(Ruling 8(v)). Frame preparation lives in the frame module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from corpus_kb.eval.textbook_index_reference import IndexReference
from corpus_kb.eval.textbook_insight_eval import ChunkRow
from corpus_kb.eval.textbook_saturation_cover import (
    completeness_curve,
    concept_richness,
    cover_row,
)
from corpus_kb.eval.textbook_saturation_frame import (
    ConceptEntity,
    UniverseRow,
    build_universe,
    chunk_blocks,
    concept_rows,
    coverage_by_block,
    gloss_blocks,
    is_symbol,
    mention_chunk_ids,
    source_counts,
)
from corpus_kb.ingestion.strategies.textbook_plan import PLAN_SCHEMA, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow

__all__ = ["FRAME_LABEL", "ConceptEntity", "build_scoreboard", "gloss_blocks"]

FRAME_LABEL = "index+KeyTerms frame recall"
#: Bound on the unmatched-by-construction list the report carries.
MAX_UNMATCHED_LIST = 100
REASON_NO_BOOK = "no_golden_book"
REASON_NO_PLAN = "no_plan"
ENCODING_LABEL = "encoding recall: the gloss block is traversed"
EFFICIENCY_LABEL = "traversal efficiency: non-skip blocks over cover size"


def _reference_recall(
    universe: Mapping[str, UniverseRow], reference: IndexReference
) -> dict[str, Any]:
    """The frame-qualified recall row over the parsed index reference."""
    found = {
        key for key, row in universe.items() if "key_terms" in row.sources or "graph" in row.sources
    }
    entries = reference.entries
    symbols = sum(1 for entry in entries if is_symbol(entry.key))
    collision_extras = sum(len(set(entry.raws)) - 1 for entry in entries)
    matchable = len(entries) - symbols - collision_extras
    matched = sum(1 for entry in entries if not is_symbol(entry.key) and entry.key in found)
    unmatched = sorted(
        entry.key for entry in entries if not is_symbol(entry.key) and entry.key not in found
    )[:MAX_UNMATCHED_LIST]
    return {
        "label": FRAME_LABEL,
        "value": round(matched / matchable, 6) if matchable else None,
        "index_entries": len(entries),
        "matchable_entries": matchable,
        "matched": matched,
        "unmatched_causes": {
            "crossrefs": reference.crossref_count,
            "symbol_headwords": symbols,
            "normalization_collisions": collision_extras,
        },
        "unmatched_list": unmatched,
        "reason_code": None if matchable else "no_matchable_entries",
    }


def _encoding_row(
    plan: TextbookPlan,
    universe: Mapping[str, UniverseRow],
    gloss: Mapping[str, int],
    mention_blocks: Mapping[str, set[int]],
) -> dict[str, Any]:
    """Encoding recall (Ruling 3) plus the record-only failure columns."""
    encodable = {key: block for key, block in gloss.items() if key in universe}
    encoded = {key: block for key, block in encodable.items() if plan.nodes[block].policy != "skip"}
    outside = {key for key, block in encodable.items() if mention_blocks.get(key, set()) - {block}}
    skip_elsewhere = [
        key
        for key in sorted(encodable)
        if key not in encoded
        and any(plan.nodes[block].policy != "skip" for block in mention_blocks.get(key, set()))
    ]
    return {
        "label": ENCODING_LABEL,
        "encodable": len(encodable),
        "encoded": len(encoded),
        "value": round(len(encoded) / len(encodable), 6) if encodable else None,
        "mentioned_outside_gloss": len(outside),
        "skip_elsewhere_failures": skip_elsewhere,
        "reason_code": None if encodable else "no_gloss_blocks",
    }


def _manifest(plan: TextbookPlan | None, reference: IndexReference | None) -> dict[str, Any]:
    """The AM-1102 manifest: table, budget, plan version, digest, roles."""
    if plan is None:
        return {
            "policy_table": None,
            "budget_tokens": None,
            "plan_version": None,
            "book_digest": None,
            "blocks_by_role": {},
            "block_policy_counts": {},
            "reference_book_digest": reference.book_digest if reference else None,
            "reference_digest_matches": None,
            "reason_code": REASON_NO_PLAN,
        }
    policies: dict[str, int] = {"deep": 0, "shallow": 0, "skip": 0}
    roles: dict[str, int] = {}
    for node in plan.nodes:
        policies[node.policy] = policies.get(node.policy, 0) + 1
        roles[node.role] = roles.get(node.role, 0) + 1
    return {
        "policy_table": plan.policy_name,
        "budget_tokens": plan.budget_tokens,
        "plan_version": PLAN_SCHEMA,
        "book_digest": plan.file_sha256,
        "blocks_by_role": {key: roles[key] for key in sorted(roles)},
        "block_policy_counts": {key: policies[key] for key in sorted(policies)},
        "reference_book_digest": reference.book_digest if reference else None,
        "reference_digest_matches": (
            None if reference is None else reference.book_digest == plan.file_sha256
        ),
        "reason_code": None,
    }


def _efficiency_row(plan: TextbookPlan, cover: Mapping[str, Any]) -> dict[str, Any]:
    """Traversal efficiency: non-skip blocks over the minimum cover size."""
    non_skip = sum(1 for node in plan.nodes if node.policy != "skip")
    size = int(cover.get("cover_size") or 0)
    return {
        "label": EFFICIENCY_LABEL,
        "non_skip_blocks": non_skip,
        "cover_size": size,
        "value": round(non_skip / size, 6) if size else None,
        "reason_code": None if size else "no_cover",
    }


def _curve_row(
    coverage_by_block: Mapping[int, list[str]], universe: Mapping[str, UniverseRow]
) -> dict[str, Any]:
    """The completeness-per-unit curve; unmatchable entries ride along."""
    curve = completeness_curve(coverage_by_block)
    curve["unmatchable_no_gloss_block"] = len(universe) - sum(
        len(keys) for keys in coverage_by_block.values()
    )
    curve["label"] = "completeness per traversed block (matchable universe)"
    return curve


def build_scoreboard(
    plan: TextbookPlan | None,
    chunks: Sequence[ChunkRow],
    relations: Sequence[RelationRow],
    concepts: Sequence[ConceptEntity],
    vectors_by_chunk: Mapping[str, Sequence[float]],
    *,
    reference: IndexReference | None = None,
    prototypes: Mapping[str, Sequence[float]] | None = None,
    embedder: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Every scoreboard row over one plan run; degraded rows stay null."""
    name_by_entity = {concept.entity_id: concept.name for concept in concepts}
    universe = build_universe(plan, [concept.name for concept in concepts], reference)
    gloss = gloss_blocks(plan) if plan is not None else {}
    block_map = chunk_blocks(plan, chunks) if plan is not None else {}
    blocks_by_key: dict[str, set[int]] = {}
    vectors_by_key: dict[str, list[Sequence[float]]] = {}
    for key, chunk_ids in mention_chunk_ids(relations, name_by_entity).items():
        blocks = {block_map[cid] for cid in chunk_ids if cid in block_map}
        if blocks:
            blocks_by_key[key] = blocks
        vectors = [vectors_by_chunk[cid] for cid in chunk_ids if cid in vectors_by_chunk]
        if vectors:
            vectors_by_key[key] = vectors
    coverage = coverage_by_block(gloss, universe) if plan is not None else {}
    cover = cover_row(coverage) if plan is not None else _degraded(None)
    curve = _curve_row(coverage, universe) if plan is not None else _degraded(None)
    encoding = (
        _encoding_row(plan, universe, gloss, blocks_by_key)
        if plan is not None
        else _degraded(ENCODING_LABEL)
    )
    efficiency = _efficiency_row(plan, cover) if plan is not None else _degraded(EFFICIENCY_LABEL)
    recall = (
        _reference_recall(universe, reference)
        if reference is not None
        else {"label": FRAME_LABEL, "value": None, "reason_code": REASON_NO_BOOK}
    )
    richness = concept_richness(vectors_by_key, prototypes or {}, embedder or {})
    return {
        "manifest": _manifest(plan, reference),
        "concept_universe": {
            "size": len(universe),
            "by_source": source_counts(universe),
            "concepts": concept_rows(universe, gloss, blocks_by_key, plan),
        },
        "concept_recall": recall,
        "encoding_recall": encoding,
        "minimum_cover": cover,
        "traversal_efficiency": efficiency,
        "completeness_curve": curve,
        "richness": richness,
    }


def _degraded(label: str | None) -> dict[str, Any]:
    """The null row a missing plan leaves: explicit None, no zeros."""
    row: dict[str, Any] = {"value": None, "reason_code": REASON_NO_PLAN}
    if label is not None:
        row["label"] = label
    return row


def print_scoreboard(scoreboard: Mapping[str, Any]) -> None:
    """One plain line per scoreboard row; degraded rows print the reason."""
    manifest = scoreboard["manifest"]
    print(f"policy table: {manifest.get('policy_table')} budget: {manifest.get('budget_tokens')}")
    print(f"plan version: {manifest.get('plan_version')} blocks: {manifest.get('blocks_by_role')}")
    for name in ("concept_recall", "encoding_recall", "traversal_efficiency"):
        row = scoreboard[name]
        reason = f" reason: {row['reason_code']}" if row.get("reason_code") else ""
        print(f"{name.replace('_', ' ')}: {row.get('value')}{reason}")
    cover = scoreboard["minimum_cover"]
    print(
        f"minimum cover: {cover.get('cover_size')} blocks"
        f" bound {cover.get('counting_bound')} optimal {cover.get('optimal')}"
    )
    curve = scoreboard["completeness_curve"]
    print(f"completeness curve: {curve.get('reading_order')}")
    print(f"richness p50: {scoreboard['richness'].get('p50')} (proposed, record only)")
