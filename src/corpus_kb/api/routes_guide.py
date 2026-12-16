"""The guide route (novice op-discovery program).

POST /api/guide — one thin adapter over the shared handler
(``tools.guide_tools.guide``), the SAME function the MCP + socket +
CLI surfaces call. Parses JSON, calls the handler, and returns
JSONResponse through ``@route_errors`` (api._body) — ONE error path.
The handler import stays inside the route body so tests can
monkeypatch the tool-module functions. A raw non-string goal passes
through: the handler owns the typed translation.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from corpus_kb.api._body import opt_int, parse_body, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID as _TENANT_DEFAULT


async def _pool() -> Any:
    from corpus_kb.api.research_http import research_pool

    return await research_pool()


@route_errors
async def guide_route(request: Request) -> JSONResponse:
    """POST /api/guide — find the operation that fits a goal."""
    from corpus_kb.tools.guide_tools import guide

    body = await parse_body(request)
    goal = body.get("goal")
    # The guide op reads no config, so no startup config rides along.
    # The raw goal passes through: a non-string goal must reach the
    # handler and come back as its typed error.
    result = await guide(
        await _pool(),
        tenant_id=body.get("tenant_id", _TENANT_DEFAULT),
        goal="" if goal is None else goal,
        k=opt_int(body.get("k"), 3, name="k"),
    )
    return JSONResponse(result)
