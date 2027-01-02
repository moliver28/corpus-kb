"""Content-identity side table helpers for ``document_content_sha`` (SYNC-04, D1).

Computes SHA-256 hashes of extracted document text and writes one row per
document on both Postgres and DuckDB through ``SqlGateway``.
"""

from __future__ import annotations

from corpus_kb.storage.gateway import SqlGateway
from corpus_kb.utils.text_identity import normalized_sha256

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

_SELECT_DOC_ID_SQL = "SELECT doc_id::text FROM documents WHERE tenant_id = $1 AND source = $2"


def compute_content_sha(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of NFC-normalized document text."""
    return normalized_sha256(text)


async def upsert_document_content_sha(
    gateway: SqlGateway,
    tenant_id: str,
    doc_id: str,
    content_sha: str,
) -> None:
    """Write or update one document's content hash inside a tenant transaction."""
    async with gateway.transaction(tenant_id) as tx:
        await tx.execute(_UPSERT_SQL, doc_id, tenant_id, content_sha)


async def upsert_projected_content_sha(
    tx: SqlGateway,
    tenant_id: str,
    source: str,
    fallback_doc_id: str,
    content_sha: str,
) -> None:
    """Resolve the stored document id and write its content hash in ``tx``."""
    surviving = await tx.fetchval(_SELECT_DOC_ID_SQL, tenant_id, source)
    doc_id = str(surviving) if surviving else fallback_doc_id
    await tx.execute(_UPSERT_SQL, doc_id, tenant_id, content_sha)
