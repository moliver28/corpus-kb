"""Claim merge to a minimal set (athena spec op 2) — dry-run planning.

The plan groups equivalent claims and picks one representative per
group. NOTHING is written: write mode is refused by the shared handler
(the AM-08 live-set policy and the AM-10 gold-pair ``tau_dup`` re-fit
must land first). The write the plan prepares — DESIGN ONLY, one
transaction, history preserved (bi-temporal: supersede, never delete) —
is exactly:

    UPDATE statements
    SET superseded_by = $rep::uuid,
        metadata = metadata || $supersede::jsonb
    WHERE tenant_id = $tenant::uuid
      AND statement_id = $absorbed::uuid
      AND superseded_by IS NULL

with the provenance block the spec names (op, group_digest,
rule_version, embedder_digest, nli_model, decided_at). Undo is a
human action via the research-reviews flow, never an op.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from corpus_kb.research.release.consensus import Candidate, build_themes

from .merge_gates import choose_representative
from .merge_plan import group_record, plan_cluster

Row = dict[str, Any]
NliFn = Callable[[str, str], Awaitable[str]]

# Deterministic scan: live atoms, hash-first order (the spec's input
# pin), with the master-topology project lens for the handler filter.
MERGE_SQL = """
SELECT s.statement_id::text AS statement_id,
       s.document_id::text AS document_id, s.statement_hash,
       s.text, s.template_id, s.confidence, s.valid_at, s.observed_at,
       s.entities, d.project_id::text AS project_id
FROM statements s
LEFT JOIN documents d ON d.doc_id = s.document_id
WHERE s.tenant_id = $1
  AND s.superseded_by IS NULL
  AND ($2::text IS NULL OR s.template_id = $2)
ORDER BY s.statement_hash ASC, s.statement_id ASC
LIMIT 1000
"""

UNRESOLVED_CONFLICTS_SQL = """
SELECT statement_a_id::text AS a, statement_b_id::text AS b
FROM statement_conflicts
WHERE tenant_id = $1
  AND verdict = 'conflict'
  AND resolved_verdict IS NULL
"""


async def fetch_merge_rows(
    pool: Any, tenant_id: str, *, template_id: str | None = None
) -> list[Row]:
    """Live rows in the pinned (statement_hash, statement_id) order."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(MERGE_SQL, tenant_id, template_id)
    return [dict(row) for row in rows]


async def fetch_conflict_pairs(pool: Any, tenant_id: str) -> set[frozenset[str]]:
    """Unresolved conflict flags as unordered statement-id pairs."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(UNRESOLVED_CONFLICTS_SQL, tenant_id)
    return {frozenset((str(r["a"]), str(r["b"]))) for r in rows}


def _candidate(row: Row, vector: list[float], index: int) -> Candidate:
    text = str(row.get("text", ""))
    return Candidate(
        run_id="merge",
        label=text[:80],
        definition=text,
        embedding=vector,
        quote=text,
        unit_id=index,
        unit_text=text,
        candidate_id=str(row.get("statement_id", "")),
    )


def _identity_groups(
    rows: list[Row],
    conflict_pairs: set[frozenset[str]],
    groups: list[dict[str, object]],
    unresolved: list[dict[str, str]],
    absorbed_ids: set[str],
) -> None:
    """Gate 0 pass: same-preimage-hash rows merge on identity alone.

    Flags win first: an identity pair carrying an unresolved conflict
    flag stays unmerged and lands in the report.
    """
    by_hash: dict[str, list[Row]] = {}
    for row in rows:
        by_hash.setdefault(str(row.get("statement_hash", "")), []).append(row)
    for hash_value in sorted(by_hash):
        members = by_hash[hash_value]
        if len(members) < 2:
            continue
        flagged = any(
            frozenset((m.get("statement_id"), n.get("statement_id"))) in conflict_pairs
            for i, m in enumerate(members)
            for n in members[i + 1 :]
        )
        if flagged:
            for i, m in enumerate(members):
                for n in members[i + 1 :]:
                    unresolved.append(
                        {
                            "a": str(m.get("statement_id", "")),
                            "b": str(n.get("statement_id", "")),
                            "reason": "conflict_flag",
                        }
                    )
            continue
        rep = choose_representative(members)
        rest = [m for m in members if m is not rep]
        for row in rest:
            absorbed_ids.add(str(row.get("statement_id", "")))
        groups.append(group_record(rep, rest, "identity"))


async def build_merge_plan(
    rows: list[Row],
    vectors: dict[str, list[float]],
    conflict_pairs: set[frozenset[str]],
    *,
    tau_dup: float,
    nli: NliFn | None,
) -> dict[str, object]:
    """The deterministic dry-run plan over pre-fetched rows.

    Gates run cheapest-first per pair: conflict flag, hash identity,
    structured compatibility, then the double-ENTAIL judge.
    """
    ordered = sorted(
        rows, key=lambda r: (str(r.get("statement_hash", "")), str(r.get("statement_id", "")))
    )
    groups: list[dict[str, object]] = []
    subsumptions: list[dict[str, object]] = []
    unresolved: list[dict[str, str]] = []
    absorbed_ids: set[str] = set()
    _identity_groups(ordered, conflict_pairs, groups, unresolved, absorbed_ids)

    pool = [row for row in ordered if str(row.get("statement_id", "")) not in absorbed_ids]
    budget = {"judged": 0}
    embedded = {
        i: vectors[str(row.get("statement_id", ""))]
        for i, row in enumerate(pool)
        if str(row.get("statement_id", "")) in vectors
    }
    if embedded:
        candidates = [_candidate(pool[i], embedded[i], i) for i in sorted(embedded)]
        for theme in build_themes(candidates, tau_dup):
            members = [pool[m.unit_id] for m in theme.members]
            if len(members) >= 2:
                await plan_cluster(
                    members,
                    conflict_pairs,
                    nli=nli,
                    budget=budget,
                    groups=groups,
                    subsumptions=subsumptions,
                    unresolved=unresolved,
                    absorbed_ids=absorbed_ids,
                )
    n_absorbed = len(absorbed_ids)
    note = "Dry run only. No rows changed."
    note += (
        " Write mode is refused until the #635 (AM-08) live-set policy"
        " and the #636 (AM-10) tau_dup re-fit land."
    )
    if any(u["reason"] == "competing" for u in unresolved):
        note += " Run conflicts-scan on the competing pairs."
    if nli is None and len(pool) > 1:
        note += " The judge was unavailable. Only identity groups merged."
    return {
        "status": "success",
        "groups": groups,
        "subsumptions": subsumptions,
        "unresolved": unresolved,
        "n_atoms": len(ordered),
        "n_groups": len(groups),
        "n_absorbed": n_absorbed,
        "reduction_ratio": round(n_absorbed / len(ordered), 6) if ordered else 0.0,
        "note": note,
    }


__all__ = [
    "build_merge_plan",
    "fetch_conflict_pairs",
    "fetch_merge_rows",
]
