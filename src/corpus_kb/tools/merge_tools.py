"""The study-merge op handler (SYNC-07).

One shared function, one catalogue row: ``project_merge``. The MCP,
HTTP, socket, and CLI surfaces are thin adapters over it. All merge
logic lives in ``corpus_kb.handlers.merge_studies`` (layering: tools
call handlers, handlers call storage).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .ingest_common import DEFAULT_TENANT_ID

if TYPE_CHECKING:
    import asyncpg

__all__ = ["project_merge"]


async def project_merge(
    pg_pool: asyncpg.Pool,
    source_slug: str,
    target_slug: str,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, object]:
    """Merge one source study into the target project, on demand.

    The slug pair resolves through research_projects (slug column, then
    name); unknown slugs raise the typed project_not_found error. The
    origin documents stay where they are — the target gains claim rows,
    and documents whose content hash the target already holds are
    skipped. Returns the ``project_merge`` envelope.
    """
    from corpus_kb.handlers.merge_studies import merge_studies

    return await merge_studies(pg_pool, source_slug, target_slug, tenant_id)
