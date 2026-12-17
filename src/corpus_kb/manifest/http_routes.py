"""Manifest-derived HTTP routes for the search family (Wave 3).

The seven search operations' POST routes derive from the manifest rows
(``search_rows``): the shared engine (``bind``) parses the body into the
domain command or the tool call and finishes the envelope. Semantics are
byte-identical to the hand-written ``api/routes_search`` adapters they
replace, and handler imports stay inside the route bodies so tests can
monkeypatch the handler-module singletons.

Route paths and methods come from the catalogue's HTTP SurfaceSpec (the
registry-first rule: the catalogue row speaks for the wire face).
``search_http_routes()`` applies the shared error decorator once at
build time; the caller owns the starlette imports. No third-party module
imports at module level — the ``manifest-import`` gate pins this
package's cold import.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.contracts.model import DEFAULT_TENANT_ID, HTTP, Operation, surfaces_of
from corpus_kb.manifest.bind import run_domain, run_tool_route
from corpus_kb.manifest.model import OpRow
from corpus_kb.manifest.search_rows import SEARCH_ROWS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from starlette.requests import Request
    from starlette.responses import Response

    # The house route shape (api._body.route_errors): the handler may
    # return any Response variant; JSON envelopes stay JSONResponse.
    RouteFn = Callable[[Request], Awaitable[Response]]
    RouteEntry = tuple[str, RouteFn, list[str]]


def catalogue_op(op_name: str) -> Operation:
    """The catalogue row for one manifest op (import-time validated)."""
    from corpus_kb.contracts import OPERATIONS

    for op in OPERATIONS:
        if op.name == op_name:
            return op
    raise ValueError(f"Manifest op {op_name!r} has no catalogue row")


def _domain_route(row: OpRow) -> RouteFn:
    """One domain-command route body (parse, bind, call, wrap)."""

    async def route(request: Request) -> Response:
        from starlette.responses import JSONResponse

        from corpus_kb.api._body import parse_body

        body = await parse_body(request)
        result = await run_domain(row, body, body.get("tenant_id", DEFAULT_TENANT_ID))
        return JSONResponse(result)

    route.__name__ = f"manifest_{row.op}"
    route.__doc__ = f"POST {row.op} (manifest row): derived search-family route."
    return route


def _tool_route(row: OpRow) -> RouteFn:
    """One tool-shaped route body (parse, pool, call, raw envelope)."""

    async def route(request: Request) -> Response:
        from starlette.responses import JSONResponse

        from corpus_kb.api._body import parse_body

        body = await parse_body(request)
        return JSONResponse(await run_tool_route(row, body))

    route.__name__ = f"manifest_{row.op}"
    route.__doc__ = f"POST {row.op} (manifest row): derived search-family route."
    return route


def search_http_routes() -> list[RouteEntry]:
    """The seven derived routes, error-decorated, in manifest order.

    Each entry is ``(path, handler, methods)`` straight from the
    catalogue's HTTP SurfaceSpec, ready for ``starlette.routing.Route``.
    """
    from corpus_kb.api._body import route_errors

    entries: list[RouteEntry] = []
    for row in SEARCH_ROWS:
        spec = surfaces_of(catalogue_op(row.op), HTTP)[0]
        if spec.method is None:
            raise ValueError(f"Op {row.op!r} declares an HTTP surface with no method")
        bare = _domain_route(row) if row.model else _tool_route(row)
        entries.append((spec.route, route_errors(bare), [spec.method]))
    return entries
