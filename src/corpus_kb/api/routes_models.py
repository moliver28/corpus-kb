"""Models route family (perf program W1-d).

POST /api/models/pull   GET /api/models   POST /api/models/use

Thin adapters: parse JSON, call the shared tool layer, return
JSONResponse. Every route runs through ``@route_errors`` (api._body) —
ONE error path. Handler imports stay inside the route bodies so tests
can monkeypatch the tool-module functions. The family needs no
database; the pool argument is unused (the handlers accept and ignore
it for surface uniformity).
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from corpus_kb.api._body import opt_int, parse_body, route_errors


@route_errors
async def models_pull_route(request: Request) -> JSONResponse:
    """POST /api/models/pull — provision one named model or extra."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.config import load_config
    from corpus_kb.tools import models_tools

    body = await parse_body(request)
    result = await models_tools.models_pull(
        await research_pool(),
        load_config(),
        target=str(body.get("target", "")),
    )
    return JSONResponse(result, status_code=200)


@route_errors
async def models_list_route(request: Request) -> JSONResponse:
    """GET /api/models — the registry with installed state and costs."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.config import load_config
    from corpus_kb.tools import models_tools

    result = await models_tools.models_list(
        await research_pool(),
        load_config(),
        limit=opt_int(request.query_params.get("limit"), 100, name="limit"),
    )
    return JSONResponse(result, status_code=200)


@route_errors
async def models_use_route(request: Request) -> JSONResponse:
    """POST /api/models/use — flip the configured model (dimension-guarded)."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.config import load_config
    from corpus_kb.tools import models_tools

    body = await parse_body(request)
    result = await models_tools.models_use(
        await research_pool(),
        load_config(),
        target=str(body.get("target", "")),
    )
    # A refused flip is 200 with the refused envelope (the body carries
    # the migration command); an unknown target is 200 + idle/refused too.
    return JSONResponse(result, status_code=200)
