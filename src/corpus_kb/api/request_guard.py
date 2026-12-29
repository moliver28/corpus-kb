"""HTTP request guard: JSON media-type and browser cross-origin checks.

Mutating requests from a browser must prove they are same-origin (or the
local dev UI origin) and JSON routes must carry ``application/json``. This
closes the simple-POST CSRF path: a cross-origin HTML form sends
``text/plain`` or form encoding and an ``Origin`` for another site.
Non-browser clients (curl, the CLI, tests) omit ``Origin`` and
``Sec-Fetch-Site`` and stay allowed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Protocol, cast

from corpus_kb.errors import UnsupportedMediaTypeError

ALLOWED_ORIGINS = frozenset({"http://localhost:3000"})
ALLOWED_FETCH_SITES = frozenset({"same-origin", "same-site", "none"})
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
MULTIPART_ROUTES = frozenset({"/api/ingest/upload"})


class AsgiApp(Protocol):
    """The ASGI callable shape the middleware wraps."""

    async def __call__(self, scope: object, receive: object, send: object) -> None: ...


class AsgiSend(Protocol):
    """The ASGI send callable."""

    async def __call__(self, message: object) -> None: ...


def _headers_of(scope: Mapping[str, object]) -> dict[str, str]:
    """Lowercased header map from a raw ASGI scope."""
    headers: dict[str, str] = {}
    raw = scope.get("headers")
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                name = bytes(item[0]).decode("latin-1").lower()
                value = bytes(item[1]).decode("latin-1")
                headers[name] = f"{headers[name]}, {value}" if name in headers else value
    return headers


def _media_type(headers: Mapping[str, str]) -> str:
    """The media type of a Content-Type header, lowercased, parameters gone."""
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _has_body(headers: Mapping[str, str]) -> bool:
    """True unless the headers prove the request body is empty."""
    if headers.get("transfer-encoding"):
        return True
    length = headers.get("content-length")
    return length is not None and length.strip() not in ("", "0")


def _origin_allowed(scope: Mapping[str, object], headers: Mapping[str, str], origin: str) -> bool:
    """Allow the local dev UI origin and the request's own origin only."""
    candidate = origin.strip().rstrip("/").lower()
    if not candidate or candidate == "null":
        return False
    if candidate in ALLOWED_ORIGINS:
        return True
    scheme = str(scope.get("scheme", "http")).lower()
    host = headers.get("host", "")
    if not host:
        return False
    return candidate == f"{scheme}://{host}".lower()


async def _send_json(send: AsgiSend, status: int, error: str, error_type: str) -> None:
    """Send one house error envelope without importing a response library."""
    body = json.dumps({"status": "error", "error": error, "error_type": error_type}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _refusal(
    scope: Mapping[str, object], headers: Mapping[str, str]
) -> tuple[int, str, str] | None:
    """Return (status, message, error_type), or None when the request is safe."""
    method = str(scope.get("method", "GET")).upper()
    if method not in MUTATING_METHODS:
        return None
    path = str(scope.get("path", ""))
    if method in BODY_METHODS and path not in MULTIPART_ROUTES:
        media = _media_type(headers)
        if media != "application/json" and not (not media and not _has_body(headers)):
            return (
                415,
                "The request must use Content-Type: application/json.",
                UnsupportedMediaTypeError.error_type,
            )
    origin = headers.get("origin")
    if origin is not None and not _origin_allowed(scope, headers, origin):
        return (403, "The cross-origin request was refused.", "forbidden")
    fetch_site = headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site.strip().lower() not in ALLOWED_FETCH_SITES:
        return (403, "The cross-origin request was refused.", "forbidden")
    return None


class RequestGuardMiddleware:
    """Pure ASGI middleware refusing unsafe mutating requests before routes."""

    def __init__(self, app: AsgiApp) -> None:
        self._app = app

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        asgi_send = cast("AsgiSend", send)
        if isinstance(scope, Mapping) and scope.get("type") == "http":
            headers = _headers_of(scope)
            refusal = _refusal(scope, headers)
            if refusal is not None:
                status, message, error_type = refusal
                await _send_json(asgi_send, status, message, error_type)
                return
        await self._app(scope, receive, send)


__all__ = [
    "ALLOWED_FETCH_SITES",
    "ALLOWED_ORIGINS",
    "AsgiApp",
    "AsgiSend",
    "RequestGuardMiddleware",
]
