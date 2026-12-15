"""HTTP fast paths for the async run contract (issue #716).

Lives apart from routes_ingest.py (250-line soft limit). The three direct
ingest routes branch here on ``wait: false`` and call the ONE shared tools
with wait disabled — the bare shared tool answers the accepted envelope,
and the audit aggregate stays on the wait path (events attach to a final
envelope only).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.api._body import opt_str, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID


async def async_ingest_text(
    body: dict[str, Any], pool: asyncpg.Pool, tenant_id: str | None = None
) -> dict[str, Any]:
    """wait=false text ingest: the bare shared tool answers accepted."""
    from corpus_kb.tools.ingest_common import ingest_text

    return await ingest_text(
        str(body["text"]),
        pool,
        source_type=str(body.get("source_type", "text")),
        tenant_id=tenant_id or body.get("tenant_id", DEFAULT_TENANT_ID),
        source=str(body.get("source", "raw_text")),
        validate=opt_str(body.get("validate")),
        scope=body.get("scope"),
        wait=False,
    )


async def async_ingest_file(
    body: dict[str, Any], pool: asyncpg.Pool, tenant_id: str | None = None
) -> dict[str, Any]:
    """wait=false file ingest: the bare shared tool answers accepted."""
    from corpus_kb.tools.ingest_tools import ingest_file

    return await ingest_file(
        str(body["file_path"]),
        pool,
        tenant_id=tenant_id or body.get("tenant_id", DEFAULT_TENANT_ID),
        source_type=body.get("source_type"),
        validate=opt_str(body.get("validate")),
        wait=False,
        scope=body.get("scope"),
    )


async def async_ingest_directory(
    body: dict[str, Any], pool: asyncpg.Pool, tenant_id: str | None = None
) -> dict[str, Any]:
    """wait=false directory ingest: the bare shared tool answers accepted."""
    from corpus_kb.tools.ingest_tools import ingest_directory

    return await ingest_directory(
        str(body["directory_path"]),
        pool,
        tenant_id=tenant_id or body.get("tenant_id", DEFAULT_TENANT_ID),
        source_type=body.get("source_type"),
        recursive=body.get("recursive", True) is not False,
        validate=opt_str(body.get("validate")),
        wait=False,
        scope=body.get("scope"),
    )


@route_errors
async def ingest_run_status_route(request: Request) -> JSONResponse:
    """GET /api/ingest/runs/{run_id} — poll one async ingest run to its final.
    No pool: the run registry is process memory, so the poll must answer
    its typed 404 even when the database is unreachable.
    """
    from corpus_kb.tools.ingest_runs import ingest_run_status

    result = await ingest_run_status(
        request.path_params["run_id"],
        tenant_id=request.query_params.get("tenant_id", DEFAULT_TENANT_ID),
    )
    return JSONResponse(result)
