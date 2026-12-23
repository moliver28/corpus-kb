"""The socket client (F3a): route-by-store seam and the one-send contract.

``resolve_route`` is the ONE shared seam helper; both store-open choke
points call it (``wired_store`` and the MCP pool open), and so does the
ingest front door, which routes the operation over the socket.

- No live server, or a POSTGRES store (a second client is safe): None —
  the caller opens in-process, exactly as before (design section 14).
- A live DuckDB-serving endpoint, fingerprint and version matching: a
  :class:`RouteTarget`; the caller routes, never a second open.
- Not a corpus-kb listener (EOF, garbage): None — in-process path; a
  real server that mismatches (store, version, token, protocol) refuses
  typed.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, NamedTuple

from corpus_kb.errors import (
    ERROR_MAP,
    ConflictError,
    CorpusError,
    DatabaseUnavailableError,
    InternalError,
    PayloadTooLargeError,
)
from corpus_kb.socket_identity import (
    IDENTITY_METHOD,
    SOCKET_LINE_LIMIT,
    ServerIdentity,
    read_token,
    store_fingerprint,
)
from corpus_kb.socket_target import _probe_live, resolve_socket_target

#: How long one identity request waits; a real server answers in milliseconds.
IDENTITY_TIMEOUT_S = 2.0
ROUTE_REQUEST_TIMEOUT_S = 900.0  # routed ops: the pipeline runs server-side

_CONNECT_TIMEOUT_S = 3.0
_DEFAULT_TIMEOUT_S = 30.0


class RouteTarget(NamedTuple):
    """A live, identity-verified server serving THIS client's store."""

    endpoint: str | int
    token: str


def _taxonomy_class_for(error_type: str) -> type[CorpusError] | None:
    """The taxonomy class whose ``error_type`` is this name, or None."""
    pending: list[type[CorpusError]] = [CorpusError]
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls is not CorpusError and cls.error_type == error_type:
            return cls
    return None


def typed_error_from_frame(frame: dict[str, Any]) -> CorpusError:
    """Rebuild the taxonomy error: the class, its exit, its Fix line."""
    message = str(frame.get("message", "The server answered an error."))
    error_type = frame.get("type")
    remediation = frame.get("remediation")
    if isinstance(error_type, str) and error_type in ERROR_MAP:
        cls = _taxonomy_class_for(error_type)
        error: CorpusError = cls(message) if cls is not None else InternalError(message)
        if cls is None:
            error.error_type = error_type
            _, _, error.cli_exit = ERROR_MAP[error_type]
        if isinstance(remediation, str) and remediation:
            error.remediation = remediation
        return error
    return InternalError(f"The server answered error code {frame.get('code')}: {message}")


def _mismatch_error(server_identity: ServerIdentity) -> ConflictError:
    """The typed refusal when the server serves something else."""
    import corpus_kb

    return ConflictError(
        f"The running Corpus-KB server serves store '{server_identity.store_name}' "
        f"at version {server_identity.version}, not this store at {corpus_kb.__version__}.",
        remediation=("Point config.yaml at the store the server serves, or stop that server."),
    )


_BUSY_REFUSAL = ConflictError(
    "A Corpus-KB server is already serving this store, and this command "
    "cannot open a single-writer store a second time.",
    remediation="Stop the server, or send the work to it. Then run the command again.",
)

_OLD_PROTOCOL_REFUSAL = ConflictError(
    "A Corpus-KB server is listening, but it does not answer the identity "
    "protocol. It predates this client.",
    remediation="Restart the server with this version. Then run the command again.",
)


def _not_json_rpc_error(target: RouteTarget) -> DatabaseUnavailableError:
    """Whatever holds the port did not answer JSON-RPC (not our server)."""
    return DatabaseUnavailableError(
        f"The program at {target.endpoint} did not answer JSON-RPC.",
        remediation="Check whether the server is still running. Then try again.",
    )


def _timeout_error(target: RouteTarget) -> DatabaseUnavailableError:
    return DatabaseUnavailableError(
        f"The Corpus-KB server at {target.endpoint} did not answer in time.",
        remediation="The server is busy or hung. Stop it, start it again. Then try again.",
    )


async def resolve_route(cfg: dict[str, Any]) -> RouteTarget | None:
    """The live same-store server to route through, or None (see module)."""
    from corpus_kb.storage.connect import config_conn_str, is_duckdb_dsn

    if not isinstance(cfg, dict):
        return None
    conn_str = config_conn_str(cfg)
    if not conn_str:
        return None
    endpoint = resolve_socket_target(cfg)
    if not await _probe_live(endpoint):
        return None
    if not is_duckdb_dsn(conn_str):
        return None
    token = read_token(cfg)
    target = RouteTarget(endpoint, token or "")
    try:
        # No local token file: send without one. A real server refuses
        # typed; a non-corpus-kb program fails the send -> None below.
        answer = await send_request(
            target, IDENTITY_METHOD, {}, timeout_s=IDENTITY_TIMEOUT_S, token=token
        )
    except TimeoutError:
        # A port we cannot identify in time: today's in-process path (a
        # hung real server answers the store's typed lock error there).
        return None
    except DatabaseUnavailableError:
        # The listener closed the line, answered garbage, or vanished:
        # not a corpus-kb server (any program can hold the port).
        return None
    except InternalError:
        # A JSON-RPC speaker without the identity method: an older
        # corpus-kb server. Name the fix instead of second-writer roulette.
        raise _OLD_PROTOCOL_REFUSAL from None
    server_identity = ServerIdentity(
        fingerprint=str(answer.get("store_fingerprint", "")),
        version=str(answer.get("package_version", "")),
        store_name=str(answer.get("store_name", "")),
    )
    if server_identity.fingerprint != store_fingerprint(conn_str):
        raise _mismatch_error(server_identity)
    import corpus_kb

    if server_identity.version != corpus_kb.__version__:
        raise _mismatch_error(server_identity)
    return target


async def refuse_if_routed(cfg: dict[str, Any]) -> None:
    """Raise the typed refusal beside a live same-store server (F3b routes)."""
    if await resolve_route(cfg) is not None:
        raise _BUSY_REFUSAL


async def send_request(
    target: RouteTarget,
    method: str,
    params: dict[str, Any],
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    token: str | None = None,
) -> dict[str, Any]:
    """One JSON-RPC request; the answer, or a typed error. No retry."""
    request: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    if token is not None:
        request["token"] = token
    try:
        reader, writer = await asyncio.wait_for(_connect(target.endpoint), _CONNECT_TIMEOUT_S)
    except TimeoutError:
        raise _timeout_error(target) from None
    except OSError as exc:
        raise DatabaseUnavailableError(
            f"The Corpus-KB server at {target.endpoint} did not accept a connection.",
            remediation="Check whether the server is still running. Then try again.",
        ) from exc
    try:
        line = json.dumps(request).encode("utf-8")
        if len(line) > SOCKET_LINE_LIMIT:
            raise PayloadTooLargeError(
                "The request is over the socket cap before it is sent. "
                "Send the content as a file path instead.",
                remediation="Send the content as a file path instead of inline text.",
            )
        writer.write(line + b"\n")
        await writer.drain()
        answer_line = await asyncio.wait_for(reader.readline(), timeout_s)
    except ValueError as exc:
        raise PayloadTooLargeError(
            "The server's answer is over the 64 KiB socket cap.",
            remediation="Stop the server and run the command in-process, or narrow the request.",
        ) from exc
    except TimeoutError as exc:
        raise _timeout_error(target) from exc
    finally:
        writer.close()
    if not answer_line:
        raise DatabaseUnavailableError(
            f"The Corpus-KB server at {target.endpoint} closed the connection without an answer.",
            remediation="Check whether the server is still running. Then try again.",
        )
    try:
        response = json.loads(answer_line.decode("utf-8"))
    except ValueError as exc:
        raise _not_json_rpc_error(target) from exc
    if not isinstance(response, dict):
        raise _not_json_rpc_error(target)
    error = response.get("error")
    if error is not None:
        frame = error if isinstance(error, dict) else {"code": -32603, "message": str(error)}
        raise typed_error_from_frame(frame)
    result = response.get("result")
    return result if isinstance(result, dict) else {}


async def _connect(endpoint: str | int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if isinstance(endpoint, int) or sys.platform == "win32":
        return await asyncio.open_connection("127.0.0.1", int(endpoint), limit=SOCKET_LINE_LIMIT)
    return await asyncio.open_unix_connection(endpoint, limit=SOCKET_LINE_LIMIT)


__all__ = [
    "IDENTITY_TIMEOUT_S",
    "ROUTE_REQUEST_TIMEOUT_S",
    "RouteTarget",
    "refuse_if_routed",
    "resolve_route",
    "send_request",
    "typed_error_from_frame",
]
