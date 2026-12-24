"""Chunk route family (issue #361): the stored-signal read.

GET /api/chunks/{chunk_id}/signals

Thin adapter: read the path id and the window query values, call the ONE
shared tool function, and return JSONResponse. Every route runs through
``@route_errors`` (api._body) -- ONE error path.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from corpus_kb.api._body import opt_int, opt_str, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID


@route_errors
async def signals_for_chunk_route(request: Request) -> JSONResponse:
    """GET /api/chunks/{chunk_id}/signals - list one chunk's stored signals."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.chunk_signal_tools import signals_for_chunk

    result = await signals_for_chunk(
        await research_pool(),
        str(request.path_params.get("chunk_id")),
        tenant_id=request.query_params.get("tenant_id", DEFAULT_TENANT_ID),
        code_id=opt_str(request.query_params.get("code_id")),
        limit=opt_int(request.query_params.get("limit"), 100, name="limit"),
        offset=opt_int(request.query_params.get("offset"), 0, name="offset"),
    )
    return JSONResponse(result)


#: The chunks family's routes; api.routes_coding appends this tuple to the
#: spread http.py already registers (http.py sits at its size ceiling).
CHUNK_ROUTES: tuple[Route, ...] = (
    Route("/api/chunks/{chunk_id}/signals", signals_for_chunk_route, methods=["GET"]),
)
