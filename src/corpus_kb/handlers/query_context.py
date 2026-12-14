"""The search-context op (moved from query_crud.py, zero-drift W8-3).

:func:`search_context` moves here byte-identical (same SQL, same tenant
transaction shape). :func:`search_context_meta` composes the search
family's degraded honesty (``query_integrity.finalize_envelope``) over the
expanded rows, so the envelope — never the rows — carries the degraded
record, and every surface serializes the declared key-set only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.domain.models import SearchContextQuery, SearchQuery, SearchResult
from corpus_kb.handlers.query_crud import _row_result
from corpus_kb.handlers.query_integrity import (
    SearchEnvelope,
    finalize_envelope,
)
from corpus_kb.storage.gateway import SqlGateway, is_gateway
from corpus_kb.storage.tenant_conn import tenant_connection

__all__ = ["search_context", "search_context_meta"]


async def search_context(
    pool: asyncpg.Pool | SqlGateway,
    base_search: Callable[[SearchQuery], Awaitable[list[SearchResult]]],
    query: SearchContextQuery,
) -> list[SearchResult]:
    """Search with surrounding context chunks."""
    base_results = await base_search(
        SearchQuery(
            tenant_id=query.tenant_id,
            query=query.query,
            k=query.k,
            scope=query.scope,
        )
    )
    if is_gateway(pool):
        async with pool.transaction(str(query.tenant_id)) as reader:
            return await _expand_context(reader, base_results, query)
    async with tenant_connection(pool, str(query.tenant_id)) as conn:
        return await _expand_context(conn, base_results, query)


async def search_context_meta(
    pool: asyncpg.Pool | SqlGateway,
    base_search_meta: Callable[[SearchQuery], Awaitable[SearchEnvelope]],
    query: SearchContextQuery,
) -> SearchEnvelope:
    """Search with surrounding context chunks, degraded record attached.

    The base search runs through ``handle_search_with_meta`` (the ONE search
    seam); the expanded rows ride the base envelope's degraded record. The
    index modes stay at the Postgres defaults: the context op serializes
    only the keys its catalogue row declares.
    """
    base = await base_search_meta(
        SearchQuery(
            tenant_id=query.tenant_id,
            query=query.query,
            k=query.k,
            scope=query.scope,
        )
    )
    if is_gateway(pool):
        async with pool.transaction(str(query.tenant_id)) as reader:
            results = await _expand_context(reader, base.results, query)
    else:
        async with tenant_connection(pool, str(query.tenant_id)) as conn:
            results = await _expand_context(conn, base.results, query)
    excluded = base.degraded_excluded
    return finalize_envelope(
        results,
        list(excluded.reasons),
        excluded_count=excluded.count,
    )


async def _expand_context(
    reader: Any,
    base_results: list[SearchResult],
    query: SearchContextQuery,
) -> list[SearchResult]:
    """Expand each result with surrounding context chunks, in base order."""
    expanded: list[SearchResult] = []
    for result in base_results:
        expanded.append(result)
        context = await reader.fetch(
            """
            SELECT c.chunk_id, c.text, c.doc_id, d.source, 0.0 AS score,
                   c.file_path, c.start_line, c.end_line, c.chunk_index, c.heading_path,
                   c.metadata
            FROM chunks c
            JOIN documents d ON c.doc_id = d.doc_id
            WHERE c.doc_id = (SELECT doc_id FROM chunks WHERE chunk_id = $1)
              AND c.tenant_id = $2
              AND c.chunk_id != $1
              AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
              AND ABS(c.chunk_index - (
                  SELECT chunk_index FROM chunks WHERE chunk_id = $1
              )) <= $3
            ORDER BY ABS(c.chunk_index - (
                SELECT chunk_index FROM chunks WHERE chunk_id = $1
            )) ASC, c.chunk_id ASC
            LIMIT $3
            """,
            str(result.chunk_id),
            str(query.tenant_id),
            query.context_chunks,
        )
        for row in context:
            expanded.append(_row_result(row, 0.0))
    return expanded
