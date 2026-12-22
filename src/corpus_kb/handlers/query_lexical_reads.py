"""Small lexical query reads (degraded-mode wave 3, decision G1).

Serves the seed-vector probe behind ``search_similar``'s honest abstain,
the chunk-text window the two ``lexical_*`` read ops rank, and the seed
presence probe behind ``lexical_similar``'s window abstain. The reads
are dual-engine: Postgres keeps the shipped pgvector schema shape
(``chunks_vectors.degraded``, migration 022); the DuckDB mirror schema
carries the same columns, so the SQL is one statement for both arms.
Dispatch mirrors ``query_crud`` (gateway transaction vs tenant
connection), storage imports only (program rule 5).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.tenant_conn import tenant_connection

if TYPE_CHECKING:
    import asyncpg

    from corpus_kb.storage.gateway import SqlGateway

__all__ = ["chunk_exists", "chunk_text_rows", "seed_vector_usable"]

_CHUNK_WINDOW_SQL = """
SELECT c.chunk_id, c.text, d.source
FROM chunks c
JOIN documents d ON c.doc_id = d.doc_id
WHERE c.tenant_id = $1 AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
ORDER BY c.chunk_id ASC
LIMIT $2
"""

_CHUNK_EXISTS_SQL = """
SELECT EXISTS (
    SELECT 1 FROM chunks
    WHERE tenant_id = $1 AND chunk_id = $2
      AND tombstoned_at IS NULL AND superseded_at IS NULL
)
"""

_SEED_VECTOR_SQL = """
SELECT EXISTS (
    SELECT 1 FROM chunks_vectors
    WHERE tenant_id = $1 AND chunk_id = $2 AND degraded = FALSE
)
"""


async def seed_vector_usable(
    pool: asyncpg.Pool | SqlGateway, *, tenant_id: str, chunk_id: str
) -> bool:
    """True when the seed chunk holds one usable (non-degraded) vector.

    The ``degraded`` flag is the stored marker for an unusable embedding
    (the zero-vector fallback the degraded ingest path wrote). A seed
    with no vector row, or a degraded one, cannot drive a distance rank.
    """
    if isinstance(pool, DuckDbGateway):
        async with pool.transaction(tenant_id) as reader:
            usable = await reader.fetchval(_SEED_VECTOR_SQL, tenant_id, chunk_id)
        return bool(usable)
    async with tenant_connection(pool, tenant_id) as conn:
        usable = await conn.fetchval(_SEED_VECTOR_SQL, tenant_id, chunk_id)
    return bool(usable)


async def chunk_text_rows(
    pool: asyncpg.Pool | SqlGateway, *, tenant_id: str, limit: int
) -> list[dict[str, Any]]:
    """The bounded chunk-text window (chunk_id ascending), dual-engine.

    ``limit`` caps the working set; the deterministic ``ORDER BY`` keeps
    the window stable when the corpus exceeds it.
    """
    if isinstance(pool, DuckDbGateway):
        async with pool.transaction(tenant_id) as reader:
            rows = await reader.fetch(_CHUNK_WINDOW_SQL, tenant_id, limit)
        return [dict(row) for row in rows]
    async with tenant_connection(pool, tenant_id) as conn:
        rows = await conn.fetch(_CHUNK_WINDOW_SQL, tenant_id, limit)
    return [dict(row) for row in rows]


async def chunk_exists(pool: asyncpg.Pool | SqlGateway, *, tenant_id: str, chunk_id: str) -> bool:
    """Whether one chunk id is in the tenant's corpus (dual-engine probe)."""
    if isinstance(pool, DuckDbGateway):
        async with pool.transaction(tenant_id) as reader:
            found = await reader.fetchval(_CHUNK_EXISTS_SQL, tenant_id, chunk_id)
    else:
        async with tenant_connection(pool, tenant_id) as conn:
            found = await conn.fetchval(_CHUNK_EXISTS_SQL, tenant_id, chunk_id)
    return bool(found)
