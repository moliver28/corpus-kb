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
    gloss_blocks,
    mention_maps,
    source_counts,
)
from corpus_kb.eval.textbook_saturation_incidence import coverage_by_mention
from corpus_kb.eval.textbook_saturation_recall import FRAME_LABEL, miss_cause, reference_recall
from corpus_kb.ingestion.strategies.textbook_plan import PLAN_SCHEMA, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow

__all__ = ["FRAME_LABEL", "ConceptEntity", "build_scoreboard", "gloss_blocks"]

REASON_NO_BOOK = "no_golden_book"
REASON_NO_PLAN = "no_plan"
ENCODING_LABEL = "encoding recall: the gloss block is traversed"
#: Scoreboard artifact version; the AM-24/AM-26 re-baseline bumps 2 to 3.
SCOREBOARD_VERSION = "3"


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
            "scoreboard_version": SCOREBOARD_VERSION,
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
        "scoreboard_version": SCOREBOARD_VERSION,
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


def _precision_row(universe: Mapping[str, UniverseRow]) -> dict[str, Any]:
    """Junk share of the pipeline-emitted term list (AM-25a, record-only)."""
    emitted = sorted(key for key, row in universe.items() if "graph" in row.sources)
    counts: dict[str, int] = {}
    for term in emitted:
        klass = miss_cause(term)
        if klass != "unharvested":
            counts[klass] = counts.get(klass, 0) + 1
    junk = sum(counts.values())
    return {
        "label": "junk share of the emitted term list (AM-25a, proposed, record only)",
        "value": round(junk / len(emitted), 6) if emitted else None,
        "emitted": len(emitted),
        "junk_by_class": {name: counts[name] for name in sorted(counts)},
        "status": "PROPOSED",
        "reason_code": None if emitted else "no_emitted_terms",
    }


def _curve_row(
    coverage_by_block: Mapping[int, list[str]], universe: Mapping[str, UniverseRow]
) -> dict[str, Any]:
    """The completeness-per-unit curve; unmatchable entries ride along."""
    curve = completeness_curve(coverage_by_block)
    covered = {key for keys in coverage_by_block.values() for key in keys}
    curve["unmatchable_no_gloss_block"] = len(universe) - len(covered)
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
    page_spans = {entry.key: entry.page_span for entry in reference.entries} if reference else None
    gloss = gloss_blocks(plan) if plan is not None else {}
    block_map = chunk_blocks(plan, chunks) if plan is not None else {}
    blocks_by_key, vectors_by_key = mention_maps(
        relations, name_by_entity, block_map, vectors_by_chunk
    )
    coverage = coverage_by_mention(plan, gloss, universe) if plan is not None else {}
    cover = cover_row(coverage) if plan is not None else _degraded(None)
    if plan is not None:
        cover["label"] = "minimum cover (mention-incidence v2, eligible roles pinned)"
        cover["degeneracy_check"] = {
            "cover_size_with_index_eligible": cover_row(
                coverage_by_mention(plan, gloss, universe, ineligible=frozenset())
            ).get("cover_size"),
            "label": "AM-24a one-off degeneracy evidence",
        }
    curve = _curve_row(coverage, universe) if plan is not None else _degraded(None)
    if plan is not None:
        curve["label"] = (
            "completeness per traversed block (matchable universe, mention-incidence v2)"
        )
    encoding = (
        _encoding_row(plan, universe, gloss, blocks_by_key)
        if plan is not None
        else _degraded(ENCODING_LABEL)
    )
    recall = (
        reference_recall(universe, reference)
        if reference is not None
        else {"label": FRAME_LABEL, "value": None, "reason_code": REASON_NO_BOOK}
    )
    richness = concept_richness(vectors_by_key, prototypes or {}, embedder or {})
    return {
        "manifest": _manifest(plan, reference),
        "concept_universe": {
            "size": len(universe),
            "by_source": source_counts(universe),
            "concepts": concept_rows(universe, gloss, blocks_by_key, plan, page_spans),
        },
        "concept_recall": recall,
        "encoding_recall": encoding,
        "minimum_cover": cover,
        "precision": _precision_row(universe),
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
    for name in ("concept_recall", "encoding_recall", "precision"):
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
