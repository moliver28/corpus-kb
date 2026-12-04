"""The routed MCP tool call (F3b, one runtime).

When the MCP session finds a live same-store server (F3a
``socket_client.resolve_route``), ``_serve_stdio`` passes the
``RouteTarget`` into the tool build, and every catalogue tool call
forwards over the socket through THIS module: one request per call, the
method the catalogue maps for that tool, the SAME arm the socket surface
serves, the SAME envelope — and no second open of the single-writer
store.

A tool the catalogue maps to no socket method (registry rows such as
``doctor``) refuses typed per call; the session still starts and the
other tools route. The routed path skips the client-side telemetry emit.
Register ops land their event server-side through their spec arms; the
search and ingest_text hand arms are declared no-event paths, so a
routed run writes no event for exactly those two tools.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from corpus_kb.errors import ConflictError

if TYPE_CHECKING:
    from corpus_kb.socket_client import RouteTarget

_NO_ARM_REFUSAL = ConflictError(
    "A Corpus-KB server is already serving this store, and this tool has "
    "no socket arm to send the work to.",
    remediation=(
        "Stop the server to use this tool in-process, or call it over HTTP while the server runs."
    ),
)


async def forward_tool_call(
    tool_name: str, route: RouteTarget, kwargs: dict[str, Any]
) -> dict[str, object]:
    """One tool call over the socket; the server's envelope comes back."""
    from corpus_kb.contracts import socket_method_for_mcp_tool
    from corpus_kb.socket_client import ROUTE_REQUEST_TIMEOUT_S, send_request

    method = socket_method_for_mcp_tool(tool_name)
    if method is None:
        raise _NO_ARM_REFUSAL
    params: dict[str, Any] = {k: v for k, v in kwargs.items() if k != "config"}
    return await send_request(
        route, method, params, timeout_s=ROUTE_REQUEST_TIMEOUT_S, token=route.token
    )


__all__ = ["forward_tool_call"]
