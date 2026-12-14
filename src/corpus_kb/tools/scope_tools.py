"""Shared project-scope resolution: one slug-to-project_id handler for all surfaces.

Zero-drift rule 1 (SYNC-05): every scoped operation resolves a ``scope`` slug
through this module instead of re-implementing slug lookups per surface.

Rules:
- Absent, blank, or ``"all"`` scope is a no-op (returns ``None``).
- Non-string scope raises a typed :class:`ValidationError`.
- Caller-supplied ``project_id`` always wins over ``scope``.
- Read lookups stay read-only (unknown slug returns ``None``); ingest lookups
  reuse an existing ``research_projects`` or ``project_tables`` project id and
  register the slug when absent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.errors import ValidationError
from corpus_kb.master.state_store import project_id_for_slug
from corpus_kb.storage.gateway import SqlGateway, as_gateway
from corpus_kb.storage.project_tables import raw_table_name

__all__ = [
    "normalize_scope",
    "resolve_ingest_project_id",
    "resolve_scope_project_id",
]

_FIND_PROJECT_SQL = (
    "SELECT project_id FROM research_projects "
    "WHERE tenant_id = $1 AND (slug = $2 OR name = $2) "
    "ORDER BY CASE WHEN slug = $2 THEN 0 ELSE 1 END LIMIT 1"
)
_FIND_TABLE_PROJECT_SQL = (
    "SELECT project_id FROM project_tables WHERE tenant_id = $1 AND table_name = $2 LIMIT 1"
)
_MIRROR_PROJECT_SQL = (
    "INSERT INTO research_projects (project_id, tenant_id, name, slug) "
    "VALUES ($1, $2, $3, $4) ON CONFLICT (tenant_id, slug) DO NOTHING"
)


def normalize_scope(scope: object) -> str | None:
    """Validate and normalize a ``scope`` argument.

    Returns the trimmed slug string, or ``None`` when absent, blank, or
    ``"all"`` (the pool-wide sentinel). Rejects non-string values with a
    typed :class:`ValidationError`.
    """
    if scope is None:
        return None
    if not isinstance(scope, str):
        raise ValidationError(
            "Scope must be a text slug.",
            remediation="Pass a project slug or omit scope, then try again.",
        )
    clean = scope.strip()
    if not clean or clean == "all":
        return None
    return clean


def _raw_table_or_none(slug: str) -> str | None:
    """Map a valid project slug to its ``raw_<slug>`` table name, or None."""
    try:
        return raw_table_name(slug)
    except ValidationError:
        return None


async def resolve_scope_project_id(
    store: asyncpg.Pool | SqlGateway | Any,
    tenant_id: str,
    scope: object,
    *,
    register: bool = False,
) -> str | None:
    """Resolve one project ``scope`` slug to its ``project_id``.

    Checks ``research_projects`` (slug first, then name) and then
    ``project_tables`` so a provisioned project keeps its deterministic id.
    When ``register=True`` and the slug is absent, registers it via
    :func:`project_id_for_slug`. When ``register=False``, returns ``None``.
    """
    slug = normalize_scope(scope)
    if slug is None:
        return None
    gw = as_gateway(store)
    async with gw.transaction(tenant_id) as tx:
        row = await tx.fetchrow(_FIND_PROJECT_SQL, tenant_id, slug)
        if row is not None:
            return str(row["project_id"])
        table = _raw_table_or_none(slug)
        if table is not None:
            table_row = await tx.fetchrow(_FIND_TABLE_PROJECT_SQL, tenant_id, table)
            if table_row is not None:
                pid = str(table_row["project_id"])
                if register:
                    await tx.execute(_MIRROR_PROJECT_SQL, pid, tenant_id, slug, slug)
                return pid
    if register:
        return await project_id_for_slug(gw, tenant_id, slug)
    return None


async def resolve_ingest_project_id(
    store: asyncpg.Pool | SqlGateway | Any,
    tenant_id: str,
    *,
    project_id: str | None = None,
    scope: object = None,
) -> str | None:
    """Resolve the effective ingest ``project_id``; caller ``project_id`` wins."""
    slug = normalize_scope(scope)
    if project_id is not None:
        return project_id
    if slug is None:
        return None
    return await resolve_scope_project_id(store, tenant_id, slug, register=True)
