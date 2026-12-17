"""Content-identity side table helpers for ``document_content_sha`` (SYNC-04, D1).

Computes SHA-256 hashes of extracted document text and writes one row per
document on both Postgres and DuckDB through ``SqlGateway``. The DuckDB
write rides the Arrow batch lane (Wave 2b): the row values pass as a
one-row Arrow table instead of bound parameters (the bind law costs
~0.8 ms a value), with identical upsert semantics.
"""

from __future__ import annotations

import hashlib
from typing import Any

from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.gateway import SqlGateway

__all__ = [
    "compute_content_sha",
    "upsert_document_content_sha",
    "upsert_projected_content_sha",
]

_UPSERT_SQL = """
    INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)
    VALUES ($1, $2, $3)
    ON CONFLICT (doc_id) DO UPDATE SET
        content_sha = EXCLUDED.content_sha,
        updated_at = NOW()
"""

_ARROW_CONFLICT_SQL = (
    "ON CONFLICT (doc_id) DO UPDATE SET content_sha = EXCLUDED.content_sha, updated_at = NOW()"
)

_SELECT_DOC_ID_SQL = "SELECT doc_id::text FROM documents WHERE tenant_id = $1 AND source = $2"


def compute_content_sha(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of extracted document text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _upsert_sha_row(tx: SqlGateway, tenant_id: str, doc_id: str, content_sha: str) -> None:
    """One row upsert; DuckDB goes through the Arrow lane, PG stays bound."""
    if isinstance(tx, DuckDbGateway):
        await tx.arrow_insert(
            "document_content_sha",
            [{"doc_id": doc_id, "tenant_id": tenant_id, "content_sha": content_sha}],
            conflict_sql=_ARROW_CONFLICT_SQL,
        )
        return
    await tx.execute(_UPSERT_SQL, doc_id, tenant_id, content_sha)


async def upsert_document_content_sha(
    gateway: SqlGateway,
    tenant_id: str,
    doc_id: str,
    content_sha: str,
) -> None:
    """Write or update one document's content hash inside a tenant transaction."""
    async with gateway.transaction(tenant_id) as tx:
        await _upsert_sha_row(tx, tenant_id, doc_id, content_sha)


async def upsert_projected_content_sha(
    tx: SqlGateway,
    tenant_id: str,
    source: str,
    fallback_doc_id: str,
    content_sha: str,
) -> None:
    """Resolve the stored document id and write its content hash in ``tx``."""
    surviving: Any = await tx.fetchval(_SELECT_DOC_ID_SQL, tenant_id, source)
    doc_id = str(surviving) if surviving else fallback_doc_id
    await _upsert_sha_row(tx, tenant_id, doc_id, content_sha)
