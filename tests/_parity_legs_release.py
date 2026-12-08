"""The release-family parity legs (pure move out of _parity_legs.py).

``_parity_legs`` sits at its line ceiling and the degraded-wave rows
pushed it over, so the release factory and its two read-only shared
legs moved here. It imports its base names from ``_parity_legs`` (the
partial-module import stays one-way), and ``_parity_legs`` imports this
module at the factory's old position — before the LEGS table needs it.
"""

from __future__ import annotations

from collections.abc import (
    Awaitable,  # noqa: F401 - re-exported base names
    Callable,
)
from typing import Any

from _parity_legs import CV, RELEASE_ID, _mcp, _sock

import corpus_kb.tools.release_tools as release_tools_module


def _release_leg(
    fn_name: str, http: str, body: dict[str, Any], mcp_args: dict[str, Any], **tool_kwargs: Any
) -> Any:
    """Shared + HTTP + socket + MCP legs for one release op."""
    fn: Callable[..., Any] = getattr(release_tools_module, fn_name)

    async def shared(ctx: dict[str, Any]) -> dict[str, Any]:
        return await fn(ctx["pool"], **tool_kwargs)

    def http_spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return {"method": "post", "path": http, "json": dict(body)}

    return {
        "shared": shared,
        "http": http_spec,
        "socket": _sock(fn_name, dict(body)),
        "mcp": _mcp(mcp_args),
    }


async def _shared_release_compare(ctx: dict[str, Any]) -> dict[str, Any]:
    return await release_tools_module.release_compare(CV, RELEASE_ID, RELEASE_ID)


async def _shared_release_status(ctx: dict[str, Any]) -> dict[str, Any]:
    return await release_tools_module.release_status(ctx["pool"], CV)
