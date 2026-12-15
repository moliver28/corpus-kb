"""The route/reference/dedup-retro op wrappers (GAP-01 rows 1-2).

Three shared functions, one per new catalogue row: ``project_route`` and
``project_reference`` (SYNC-08) plus ``dedup_retro`` (SYNC-04 second
half). Each one calls its handler in ``corpus_kb.handlers`` (layering:
tools call handlers, handlers call storage). The MCP, HTTP, socket, and
CLI surfaces are thin adapters over these functions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .ingest_common import DEFAULT_TENANT_ID

if TYPE_CHECKING:
    import asyncpg

__all__ = ["dedup_retro", "project_reference", "project_route"]


async def project_route(
    pg_pool: asyncpg.Pool,
    slug: str | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, object]:
    """Get or set the tenant's active project binding."""
    from corpus_kb.handlers.project_route import project_route as _route

    return await _route(pg_pool, tenant_id, slug)


async def project_reference(
    pg_pool: asyncpg.Pool,
    slug: str,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, object]:
    """List the documents one project references through its claims."""
    from corpus_kb.handlers.project_route import project_reference as _reference

    return await _reference(pg_pool, tenant_id, slug)


async def dedup_retro(
    pg_pool: asyncpg.Pool,
    scope: str | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, object]:
    """Backfill missing content hashes and report duplicate groups."""
    from corpus_kb.handlers.dedup_retro import dedup_retro as _retro

    return await _retro(pg_pool, tenant_id, scope)
