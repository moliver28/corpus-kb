"""Shared plumbing for the parity leg tables (the split keeps the main
module under its size ceiling).

Holds the leg-invocation helpers (``_Leg`` plus the HTTP / socket / MCP
spec builders) and the constant ids both leg modules use. One definition
each; ``_parity_legs`` re-exports so the test file's import path stays
stable.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

TENANT = "00000000-0000-0000-0000-000000000001"
CV = "11111111-1111-1111-1111-111111111111"  # codebook version id
DOC_ID = "00000000-0000-0000-0000-00000000000d"


def _post(path: str, body: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return {"method": "post", "path": path, "json": dict(body)}

    return spec


def _get(path: str, params: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return {"method": "get", "path": path, "params": dict(params)}

    return spec


def _post_multipart(path: str, filename: str, content: str) -> Any:
    """One multipart-form POST leg (the upload route's shape)."""

    def spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return {
            "method": "post_multipart",
            "path": path,
            "files": {"file": (filename, content, "text/plain")},
        }

    return spec


@dataclass(frozen=True)
class _Leg:
    """The invocation plan for one catalogue operation."""

    shared: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
    http: Callable[[dict[str, Any]], dict[str, Any]]
    socket: Callable[[dict[str, Any]], tuple[str, dict[str, Any]]] | None = None
    # MCP tool arguments (ops with an MCP surface; the catalogue
    # registers those tools under the operation's own name).
    mcp: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _sock(method: str, params: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return method, dict(params)

    return spec


def _mcp(args: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return dict(args)

    return spec
