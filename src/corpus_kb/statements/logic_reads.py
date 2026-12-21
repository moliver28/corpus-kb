"""Read paths for the claim-logic ops (athena spec op 3).

SQL only; the operators stay pure. The evidence scan mirrors the
beliefs rebuild scan exactly (same shape, same bound, same conflicted
flag), so a pooled posterior here agrees with a ``beliefs_current``
rebuild on shared evidence. All reads are tenant-scoped and
deterministic; the readonly transaction keeps the op a read.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.storage.store_utils import entity_names
from corpus_kb.utils.stance import stance_of

Row = dict[str, Any]

# One statement by id (live only), for the pair operators.
STATEMENT_BY_ID_SQL = """
SELECT statement_id::text AS statement_id,
       document_id::text AS document_id, statement_hash, text,
       template_id, confidence, valid_at, observed_at, entities
FROM statements
WHERE tenant_id = $1
  AND statement_id = $2::uuid
  AND superseded_by IS NULL
"""

# The evidence scan: mirrors beliefs/store.py SCAN_SQL (same bound and
# order) plus the conflicted flag the rebuild discounts.
EVIDENCE_SCAN_SQL = """
SELECT s.statement_id::text AS statement_id, s.text, s.template_id, s.confidence,
       s.exchange_id, s.superseded_by::text AS superseded_by, s.observed_at, s.entities,
       EXISTS (
           SELECT 1 FROM statement_conflicts c
           WHERE c.tenant_id = s.tenant_id
             AND c.verdict = 'conflict'
             AND (c.statement_a_id = s.statement_id OR c.statement_b_id = s.statement_id)
       ) AS conflicted
FROM statements s
WHERE s.tenant_id = $1
ORDER BY s.observed_at ASC, s.statement_id
LIMIT 2000
"""

# Unresolved conflict flags: all of them, or one statement's pairs.
UNRESOLVED_FLAGS_SQL = """
SELECT conflict_id::text AS conflict_id,
       statement_a_id::text AS a, statement_b_id::text AS b,
       anchor_name, kind, gate_reached, verdict, nli_verdict
FROM statement_conflicts
WHERE tenant_id = $1
  AND verdict = 'conflict'
  AND resolved_verdict IS NULL
  AND ($2::uuid IS NULL OR statement_a_id = $2::uuid OR statement_b_id = $2::uuid)
ORDER BY created_at DESC, conflict_id
LIMIT 50
"""

# Documents carrying one claim kind (by preimage hash), for the
# entailment operator's conditional co-occurrence support.
DOCS_FOR_HASH_SQL = """
SELECT DISTINCT document_id::text AS document_id
FROM statements
WHERE tenant_id = $1
  AND statement_hash = $2
  AND superseded_by IS NULL
"""

# Same-template live rows: the uplevel parent-candidate scope.
SCOPE_ROWS_SQL = """
SELECT statement_id::text AS statement_id,
       document_id::text AS document_id, statement_hash, text,
       template_id, confidence, valid_at, observed_at
FROM statements
WHERE tenant_id = $1
  AND superseded_by IS NULL
  AND template_id = $2
  AND statement_id <> $3::uuid
ORDER BY observed_at ASC, statement_id ASC
LIMIT 500
"""


async def fetch_statement(pool: Any, tenant_id: str, statement_id: str) -> Row | None:
    """One live statement row, or None when absent or superseded."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        row = await conn.fetchrow(STATEMENT_BY_ID_SQL, tenant_id, statement_id)
    return dict(row) if row is not None else None


async def fetch_evidence_rows(pool: Any, tenant_id: str) -> list[Row]:
    """The beliefs-mirror scan with entity names unfolded."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(EVIDENCE_SCAN_SQL, tenant_id)
    out: list[Row] = []
    for row in rows:
        item = dict(row)
        item["entity_names"] = entity_names(item.get("entities"))
        out.append(item)
    return out


async def fetch_unresolved_flags(
    pool: Any, tenant_id: str, statement_id: str | None = None
) -> list[Row]:
    """Unresolved conflict flags, newest first (the W3 detector's output)."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(UNRESOLVED_FLAGS_SQL, tenant_id, statement_id)
    return [dict(row) for row in rows]


async def fetch_documents_for_hash(pool: Any, tenant_id: str, statement_hash: str) -> list[str]:
    """Distinct documents carrying one claim kind (live rows only)."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(DOCS_FOR_HASH_SQL, tenant_id, statement_hash)
    return sorted(str(row["document_id"]) for row in rows)


async def fetch_scope_rows(
    pool: Any, tenant_id: str, *, template_id: str, exclude_statement_id: str
) -> list[Row]:
    """Same-template live rows minus the excluded statement (deterministic)."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(SCOPE_ROWS_SQL, tenant_id, template_id, exclude_statement_id)
    return [dict(row) for row in rows]


def tenant_positive_ratio(rows: list[Row]) -> float | None:
    """The tenant stance ratio (the beliefs empirical-Bayes prior input)."""
    stances = [stance_of(str(row.get("text", ""))) for row in rows]
    known = [s for s in stances if s]
    if not known:
        return None
    return known.count("positive") / len(known)
