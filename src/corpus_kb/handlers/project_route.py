"""The project route/reference pair (SYNC-08, GAP-01 row 2).

Two read-mostly ops over the master tables:

- ``project_route``: get or set the tenant's active project
  (``master_state.active_project_id``, migration 048/049 — the column
  exists on both engines). With ``slug`` the op binds the active project;
  without it the op reports the current binding. Clearing is explicit:
  pass ``slug=""`` to unbind (the envelope then reports null).
- ``project_reference``: the documents a project references — its claim
  rows joined to the origin document rows, oldest id first. Read-only;
  the origin documents never move (decision D2).

Best-guess register (PR body carries the confidence labels): GUESS(medium)
route = the active-project lens on ``master_state``; GUESS(medium)
reference = the resolved claim-to-document read; no new tables, no new
migrations. Layering: tools call this module; this module calls storage.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.errors import ValidationError
from corpus_kb.storage.gateway import SqlGateway, as_gateway

if TYPE_CHECKING:
    import asyncpg

__all__ = ["project_reference", "project_route"]


async def _resolve_slug(gw: SqlGateway, tenant_id: str, slug: str) -> str:
    """The research_projects id for one slug (slug column, then name)."""
    from corpus_kb.handlers.merge_studies import _resolve_project_id_tx

    return await _resolve_project_id_tx(gw, tenant_id, slug)


async def project_route(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    slug: str | None = None,
) -> dict[str, object]:
    """Get or set the tenant's active project.

    Returns ``{status, active_project_id, active_project_slug, changed}``.
    ``changed`` is true only when the call wrote a new binding. An unknown
    slug raises the typed ``project_not_found`` error; an explicit empty
    string unbinds and reports nulls.
    """
    gateway = as_gateway(pg_pool)
    async with gateway.transaction(tenant_id) as tx:
        changed = False
        if slug is None:
            active_id = await tx.fetchval(
                "SELECT active_project_id::text FROM master_state WHERE tenant_id = $1",
                tenant_id,
            )
        elif slug == "":
            await tx.execute(
                "DELETE FROM master_state WHERE tenant_id = $1",
                tenant_id,
            )
            active_id = None
            changed = True
        else:
            active_id = await _resolve_slug(tx, tenant_id, slug.strip())
            await tx.execute(
                "INSERT INTO master_state (tenant_id, active_project_id, since_ts)"
                " VALUES ($1, $2::uuid, NOW())"
                " ON CONFLICT (tenant_id) DO UPDATE SET"
                " active_project_id = EXCLUDED.active_project_id,"
                " since_ts = NOW(), updated_ts = NOW()",
                tenant_id,
                active_id,
            )
            changed = True
        active_slug: str | None = None
        if active_id is not None:
            active_slug = await tx.fetchval(
                "SELECT slug FROM research_projects WHERE tenant_id = $1 AND project_id = $2::uuid",
                tenant_id,
                active_id,
            )
            if active_slug is not None:
                active_slug = str(active_slug)
    return {
        "status": "success",
        "active_project_id": active_id,
        "active_project_slug": active_slug,
        "changed": changed,
    }


async def project_reference(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    slug: str,
) -> dict[str, object]:
    """List the documents one project references through its claims.

    Returns ``{status, entries, count}``; entries order by document id
    (zero-drift rule 9) and carry ``{doc_id, source_project_id, source,
    source_type}``. The slug is required — the whole master without a
    scope is ``project_claim_list``'s job.
    """
    if not isinstance(slug, str) or not slug.strip():
        raise ValidationError(
            "slug is required.",
            remediation="Pass the project slug, like meeting-notes, then try again.",
        )
    gateway = as_gateway(pg_pool)
    async with gateway.transaction(tenant_id) as tx:
        project_id = await _resolve_slug(tx, tenant_id, slug.strip())
        rows = await tx.fetch(
            "SELECT c.doc_id::text AS doc_id,"
            " c.source_project_id::text AS source_project_id,"
            " d.source AS source, d.source_type AS source_type"
            " FROM project_claims c"
            " LEFT JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id"
            " WHERE c.tenant_id = $1 AND c.project_id = $2::uuid"
            " ORDER BY c.doc_id",
            tenant_id,
            project_id,
        )
    entries = [
        {
            "doc_id": str(row["doc_id"]),
            "source_project_id": row["source_project_id"],
            "source": row["source"],
            "source_type": row["source_type"],
        }
        for row in rows
    ]
    return {"status": "success", "entries": entries, "count": len(entries)}
