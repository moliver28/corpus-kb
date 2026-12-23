"""Leg spec constructors for the deep-parity harness.

The invocation plan for one catalogue operation (``_Leg``) and the tiny
builders that shape each surface's request. Split out of ``_parity_legs``
so the shared legs file stays under its size ceiling.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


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
    # MCP args (catalogue MCP surfaces only; the server is row-generated).
    mcp: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _sock(method: str, params: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return method, dict(params)

    return spec


def _mcp(args: dict[str, Any]) -> Any:
    def spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return dict(args)

    return spec
