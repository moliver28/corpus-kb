"""Claim-space saturation over live statement atoms (athena spec op 1).

One read-only report: is the corpus still yielding NEW claim kinds, or
only repeating known ones? Statement-text vectors come from the
provenance-keyed cached embed path at op time (statements carry no
embedding column). The verdict gate is the incidence coverage score,
never a raw new-claim count (Heaps: counts never plateau). Thin data
is an honest ``insufficient_data`` row, never a guess.

Live-set policy for ``superseded_by`` (issue #635): superseded rows are
EXCLUDED. The scan reads live atoms only, so a retired claim never
inflates the richness counts. Pinned by
``tests/test_statements_liveset_policy.py``.

Scopes: the fetched universe, then per master-topology project
(documents.project_id, migration 049; unlinked rows ride the explicit
``none`` bucket), then per claim template.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from . import saturation_report as report

EmbedFn = Callable[[str], Awaitable[list[float] | None]]
Row = dict[str, Any]

# Deterministic scan: live atoms only (the #635 live-set policy: superseded
# rows are excluded at SQL), observed order, bounded like the beliefs scan
# (2000). The LEFT JOIN carries the project lens.
SATURATION_SQL = """
SELECT s.statement_id::text AS statement_id,
       s.document_id::text AS document_id, s.text,
       s.template_id, s.observed_at,
       d.project_id::text AS project_id
FROM statements s
LEFT JOIN documents d ON d.doc_id = s.document_id
WHERE s.tenant_id = $1
  AND s.superseded_by IS NULL
  AND ($2::text IS NULL OR s.template_id = $2)
ORDER BY s.observed_at ASC, s.statement_id ASC
LIMIT 2000
"""


async def fetch_saturation_rows(
    pool: Any, tenant_id: str, *, template_id: str | None = None
) -> list[Row]:
    """Live statement rows in the deterministic cluster input order."""
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant_id, readonly=True) as conn:
        rows = await conn.fetch(SATURATION_SQL, tenant_id, template_id)
    return [dict(row) for row in rows]


async def embed_rows(rows: list[Row], embed_fn: EmbedFn) -> dict[int, list[float]]:
    """Op-time statement vectors; abstentions are excluded and counted."""
    vectors: dict[int, list[float]] = {}
    for index, row in enumerate(rows):
        vec = await embed_fn(str(row.get("text", "")))
        if vec:
            vectors[index] = vec
    return vectors


async def build_saturation(
    rows: list[Row],
    *,
    tau_dup: float,
    embed_fn: EmbedFn,
    embedder_info: dict[str, object],
) -> dict[str, object]:
    """The full saturation envelope over pre-fetched rows.

    ``embed_fn`` returns a unit vector or None (abstain). Scopes: the
    fetched universe, then per project, then per template.
    """
    vectors = await embed_rows(rows, embed_fn)
    overall = report.scope_report("tenant", "tenant", rows, vectors, tau_dup)
    scopes: list[dict[str, object]] = [overall]
    buckets: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(rows):
        project = str(row.get("project_id") or "none")
        buckets.setdefault(("project", project), []).append(index)
        buckets.setdefault(("template", str(row.get("template_id", ""))), []).append(index)
    for (kind, name), indices in sorted(buckets.items()):
        sub_rows = [rows[i] for i in indices]
        sub_vectors = {
            position: vectors[original]
            for position, original in enumerate(indices)
            if original in vectors
        }
        scopes.append(report.scope_report(name, kind, sub_rows, sub_vectors, tau_dup))
    judged = [s for s in scopes if s.get("verdict") != "insufficient_data"]
    status = "success" if judged else "insufficient_data"
    return {
        "status": status,
        "scopes": scopes,
        "clusters_top": report.clusters_top(rows, vectors, tau_dup) if vectors else [],
        "discovery_counts": report.discovery_counts(rows, vectors, tau_dup) if vectors else [],
        "embedder": embedder_info,
        "tau_dup": round(tau_dup, 4),
        "note": "Coverage is the only gate. Scopes under 20 documents carry no verdict.",
    }
