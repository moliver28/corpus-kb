"""The on-demand study merge (SYNC-07, merge-studies v1).

One conservative operation: fold one source study's documents into a
target project as claims. The origin documents never move (decision D2:
``project_claims`` is the only membership model); the target keeps its
own rows. Dedup rides the SYNC-04 ``document_content_sha`` side table: a
source document whose content hash already exists in the target (as an
origin document or as a claim) is skipped, so a re-merge of the same
study answers counts and writes nothing new.

Conservative edges (best-guess register, PR body):
- No conflict resolution: first writer wins; a claim row that already
  exists is an idempotent no-op, never a rewrite.
- No auto-adopt and no scheduler: the op runs only when called (D3,
  ``master.adopt_on_start`` defaults to False).
- A source document without a content-hash row cannot be proven a
  duplicate, so it merges.
- The guard compares the two slugs as text; two distinct slugs that
  resolve to one project id fold as an idempotent no-op.

The reference held one 1,041-line ``merge_studies.py``; this port keeps
one module under the 250-line ceiling and splits later if behavior
grows. Layering: tools call this module; this module calls storage.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.errors import ProjectNotFoundError, ValidationError
from corpus_kb.storage.gateway import SqlGateway, as_gateway

if TYPE_CHECKING:
    import asyncpg

__all__ = ["merge_studies"]

# One claim insert per surviving document. The RETURNING row tells a
# real insert from an ON CONFLICT no-op, so a raced second run reports
# honestly.
_CLAIM_INSERT_SQL = (
    "INSERT INTO project_claims (tenant_id, project_id, doc_id, source_project_id)"
    " VALUES ($1, $2::uuid, $3::uuid, $4::uuid)"
    " ON CONFLICT (tenant_id, project_id, doc_id) DO NOTHING"
    " RETURNING project_id"
)


def _clean_slug(slug: object, name: str) -> str:
    """Validate and strip one caller slug; ``name`` names it in errors."""
    if not isinstance(slug, str) or not slug.strip():
        raise ValidationError(
            f"{name} is required.",
            remediation=f"Pass the {name.replace('_', ' ')}, like meeting-notes, then try again.",
        )
    return slug.strip()


async def _resolve_project_id_tx(gw: SqlGateway, tenant_id: str, slug: str) -> str:
    """The research_projects id for one slug; the slug column first, then name.

    The slug column comes from migration 049/duck 050; older rows may
    only carry the project name, so the name probe stays as the
    fallback. An unknown slug raises the typed project_not_found error.
    """
    row = await gw.fetchrow(
        "SELECT project_id::text AS project_id FROM research_projects"
        " WHERE tenant_id = $1 AND slug = $2",
        tenant_id,
        slug,
    )
    if row is None:
        row = await gw.fetchrow(
            "SELECT project_id::text AS project_id FROM research_projects"
            " WHERE tenant_id = $1 AND name = $2",
            tenant_id,
            slug,
        )
    if row is None:
        raise ProjectNotFoundError(f"No project matches the slug {slug!r}.")
    return str(row["project_id"])


async def merge_studies(
    pg_pool: asyncpg.Pool,
    source_slug: str,
    target_slug: str,
    tenant_id: str,
) -> dict[str, object]:
    """Claim every source study document into the target project, dedup by hash.

    Returns ``{status, source_project_id, target_project_id, merged,
    skipped_duplicates, already_claimed, entries}``. Entries order by
    document id so harnesses can snapshot the answer (zero-drift rule 9).
    """
    source_slug = _clean_slug(source_slug, "source_slug")
    target_slug = _clean_slug(target_slug, "target_slug")
    if source_slug == target_slug:
        raise ValidationError(
            "source_slug and target_slug must be two different projects.",
            remediation="Pass the study slug and the master project slug, then try again.",
        )
    gateway = as_gateway(pg_pool)
    # The gateway transaction sets the tenant GUC first, so the
    # RLS-guarded reads and the claim inserts see the right tenant.
    async with gateway.transaction(tenant_id) as tx:
        source_id = await _resolve_project_id_tx(tx, tenant_id, source_slug)
        target_id = await _resolve_project_id_tx(tx, tenant_id, target_slug)
        # The source study's documents, oldest id first, with the
        # content hash when SYNC-04 recorded one.
        source_rows = await tx.fetch(
            "SELECT d.doc_id::text AS doc_id, s.content_sha AS content_sha"
            " FROM documents d LEFT JOIN document_content_sha s ON s.doc_id = d.doc_id"
            " WHERE d.tenant_id = $1 AND d.project_id = $2::uuid"
            " ORDER BY d.doc_id",
            tenant_id,
            source_id,
        )
        # Every content hash the target already holds: its own origin
        # documents plus anything ever claimed into it.
        target_rows = await tx.fetch(
            "SELECT s.content_sha AS content_sha"
            " FROM documents d JOIN document_content_sha s ON s.doc_id = d.doc_id"
            " WHERE d.tenant_id = $1 AND d.project_id = $2::uuid"
            " AND s.content_sha IS NOT NULL"
            " UNION SELECT s.content_sha FROM project_claims c"
            " JOIN document_content_sha s ON s.doc_id = c.doc_id"
            " WHERE c.tenant_id = $1 AND c.project_id = $2::uuid"
            " AND s.content_sha IS NOT NULL",
            tenant_id,
            target_id,
        )
        target_shas = {str(row["content_sha"]) for row in target_rows}
        # Claims that already point into the target, so a repeat merge
        # counts them as idempotent no-ops instead of new work.
        claimed_rows = await tx.fetch(
            "SELECT c.doc_id::text AS doc_id FROM project_claims c"
            " WHERE c.tenant_id = $1 AND c.project_id = $2::uuid",
            tenant_id,
            target_id,
        )
        claimed = {str(row["doc_id"]) for row in claimed_rows}
        merged = 0
        skipped = 0
        already = 0
        entries: list[dict[str, str]] = []
        for row in source_rows:
            doc_id = str(row["doc_id"])
            sha = row["content_sha"]
            action: str
            if doc_id in claimed:
                action = "already_claimed"
                already += 1
            elif sha is not None and str(sha) in target_shas:
                action = "duplicate"
                skipped += 1
            else:
                inserted = await tx.fetchrow(
                    _CLAIM_INSERT_SQL, tenant_id, target_id, doc_id, source_id
                )
                if inserted is None:
                    action = "already_claimed"
                    already += 1
                else:
                    action = "merged"
                    merged += 1
            entries.append({"doc_id": doc_id, "action": action})
    return {
        "status": "success",
        "source_project_id": source_id,
        "target_project_id": target_id,
        "merged": merged,
        "skipped_duplicates": skipped,
        "already_claimed": already,
        "entries": entries,
    }
