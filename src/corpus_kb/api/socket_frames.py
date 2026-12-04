"""JSON-RPC wire frames for the socket server (F3a).

Protocol frames stay exactly ``{code, message}``. A taxonomy failure
adds the declared extras ``type`` and ``remediation`` — declared in the
parity test's ``SOCKET_ERROR_ALLOWED_EXTRA`` — so the client rebuilds
the typed error: one exit per failure class, and the Fix line rides the
wire. Nothing else may add keys to an error body.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.errors import ConflictError, CorpusError

#: The typed refusal for a request whose token does not match.
TOKEN_REFUSAL = ConflictError(
    "The socket token does not match this server.",
    remediation=(
        "Run the command from the same user account that started the server. Then try again."
    ),
)

#: The typed refusal for server_info on a server with no identity.
IDENTITY_REFUSAL = ConflictError(
    "This server carries no store identity. Start it with corpus-kb start.",
    remediation="Restart the server with the current version. Then try again.",
)


def error_frame(
    code: int,
    message: str,
    req_id: Any = None,
    *,
    error_type: str | None = None,
    remediation: str | None = None,
) -> dict[str, Any]:
    """One JSON-RPC error response; extras only for taxonomy failures."""
    body: dict[str, Any] = {"code": code, "message": message}
    if error_type is not None:
        body["type"] = error_type
    if remediation is not None:
        body["remediation"] = remediation
    return {"jsonrpc": "2.0", "id": req_id, "error": body}


def typed_error_frame(exc: CorpusError, req_id: Any) -> dict[str, Any]:
    """The error frame for one taxonomy failure, with the declared extras."""
    return error_frame(
        exc.socket_code,
        str(exc),
        req_id,
        error_type=exc.error_type,
        remediation=exc.remediation,
    )


def overrun_error_frame() -> dict[str, Any]:
    """The typed frame for a request line over the explicit reader cap."""
    from corpus_kb.api.socket_identity import refuse_unknown_payload

    overrun = refuse_unknown_payload()
    return typed_error_frame(overrun, req_id=None)


__all__ = [
    "IDENTITY_REFUSAL",
    "TOKEN_REFUSAL",
    "error_frame",
    "overrun_error_frame",
    "typed_error_frame",
]
