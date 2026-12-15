"""The retro content-hash backfill (SYNC-04 second half, GAP-01 row 1).

One conservative operation over the SYNC-04 ``document_content_sha`` side
table: scan the tenant's documents, backfill the content hash for rows the
ingest writers (#757) never hashed, and report duplicate groups. Nothing is
deleted (SYNC-00 stop gate: a duplicate delete is a destructive step that
needs Michael's say so).

Best-guess register (PR body carries the confidence labels):
- The retro hash labels its scheme: ``sha256("<retro:v1>" + texts)`` over
  the stored chunk texts joined with ``""`` in ``chunk_index`` order. Ingest
  hashes the pre-chunk extracted text, so a retro hash and an ingest hash
  are comparable only within their own scheme; the op reports retro-scheme
  duplicates only.
- A document with no stored chunks cannot be hashed; the envelope counts
  it under ``skipped_no_text``.
- Order is stable (zero-drift rule 9): entries and duplicate groups sort
  by document id and hash.

Layering: tools call this module; this module calls storage.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.storage.document_content_sha import compute_content_sha
from corpus_kb.storage.gateway import SqlGateway

if TYPE_CHECKING:
    import asyncpg

__all__ = ["dedup_retro"]

_RETRO_SCHEME = "retro:v1"


def _retro_sha(texts: list[str]) -> str:
    """The labeled retro hash over chunk texts in stored order."""
    joined = "".join(texts)
    return compute_content_sha(f"{_RETRO_SCHEME}\x00{joined}")


async def _resolve_scope_id(gw: SqlGateway, tenant_id: str, scope: str) -> str:
    """The project id for one scope slug (slug column, then name)."""
    from corpus_kb.handlers.merge_studies import _resolve_project_id_tx

    return await _resolve_project_id_tx(gw, tenant_id, scope)


async def dedup_retro(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    scope: str | None = None,
) -> dict[str, object]:
    """Backfill missing content hashes and report duplicate groups.

    Returns ``{status, scanned, backfilled, already_hashed,
    skipped_no_text, duplicate_groups, duplicates}``. ``duplicates`` holds
    one entry per hash with more than one document:
    ``{content_sha, count, doc_ids}``, ordered by hash.
    """
    from corpus_kb.storage.gateway import as_gateway

    gateway = as_gateway(pg_pool)
    async with gateway.transaction(tenant_id) as tx:
        scope_id: str | None = None
        if scope:
            scope_id = await _resolve_scope_id(tx, tenant_id, scope.strip())
        if scope_id is not None:
            rows = await tx.fetch(
                "SELECT d.doc_id::text AS doc_id, s.content_sha AS content_sha"
                " FROM documents d"
                " JOIN project_claims c ON c.tenant_id = d.tenant_id AND c.doc_id = d.doc_id"
                " LEFT JOIN document_content_sha s ON s.doc_id = d.doc_id"
                " WHERE d.tenant_id = $1 AND c.project_id = $2::uuid"
                " ORDER BY d.doc_id",
                tenant_id,
                scope_id,
            )
        else:
            rows = await tx.fetch(
                "SELECT d.doc_id::text AS doc_id, s.content_sha AS content_sha"
                " FROM documents d"
                " LEFT JOIN document_content_sha s ON s.doc_id = d.doc_id"
                " WHERE d.tenant_id = $1"
                " ORDER BY d.doc_id",
                tenant_id,
            )
        scanned = 0
        backfilled = 0
        already = 0
        no_text = 0
        hashed: dict[str, str] = {}
        for row in rows:
            doc_id = str(row["doc_id"])
            scanned += 1
            sha = row["content_sha"]
            if sha is not None and str(sha):
                already += 1
                hashed[doc_id] = str(sha)
                continue
            chunk_rows = await tx.fetch(
                "SELECT text FROM chunks WHERE tenant_id = $1 AND doc_id = $2::uuid"
                " ORDER BY chunk_index",
                tenant_id,
                doc_id,
            )
            texts = [str(row["text"] or "") for row in chunk_rows]
            if not texts or not any(texts):
                no_text += 1
                continue
            new_sha = _retro_sha(texts)
            await tx.execute(
                "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)"
                " VALUES ($1::uuid, $2, $3)"
                " ON CONFLICT (doc_id) DO UPDATE SET"
                " content_sha = EXCLUDED.content_sha, updated_at = NOW()",
                doc_id,
                tenant_id,
                new_sha,
            )
            backfilled += 1
            hashed[doc_id] = new_sha
        duplicates = _duplicate_groups(hashed)
    return {
        "status": "success",
        "scanned": scanned,
        "backfilled": backfilled,
        "already_hashed": already,
        "skipped_no_text": no_text,
        "duplicate_groups": len(duplicates),
        "duplicates": duplicates,
    }


def _duplicate_groups(hashed: dict[str, str]) -> list[dict[str, object]]:
    """Group documents by hash; keep groups with more than one document."""
    by_sha: dict[str, list[str]] = {}
    for doc_id in sorted(hashed):
        by_sha.setdefault(hashed[doc_id], []).append(doc_id)
    return [
        {"content_sha": sha, "count": len(doc_ids), "doc_ids": doc_ids}
        for sha, doc_ids in sorted(by_sha.items())
        if len(doc_ids) > 1
    ]
