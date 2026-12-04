"""The per-server socket identity facts (F3a): token, fingerprint, limits.

One server = one endpoint = one identity. The server writes a random
token into the data home when it starts; a client reads the same file
and sends the token with every request, and the server refuses requests
whose token does not match (design section 10: identity alone does not
stop a rogue listener). The store fingerprint is a SHA256 over the
CANONICAL store id — never the DSN text, because a DSN can carry a
password. Both sides derive every fact from the same config, so two
processes agree without a shared parent.

The reader cap is explicit (64 KiB per line, both ends). A line over the
cap answers a typed ``payload_too_large`` frame; it never dies silently.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from corpus_kb.server_port import coerce_server_port

if TYPE_CHECKING:
    from corpus_kb.api.socket import JSONRPCServer
    from corpus_kb.errors import PayloadTooLargeError

#: One JSON-RPC line is at most this many bytes, server reader and client
#: reader alike (the asyncio default was the same value; it is now a named
#: decision). Larger routed payloads answer a typed refusal instead of
#: passing — send big content as a file path, not as inline text.
SOCKET_LINE_LIMIT = 64 * 1024

#: The reserved identity method. OUTSIDE the op catalogue: a catalogue
#: row would gain four surfaces, and the compat freeze forbids that.
IDENTITY_METHOD = "server_info"

#: Where the token files live when the test seam does not move it.
_DATA_HOME: Path | None = None


class ServerIdentity(NamedTuple):
    """What a server knows about the store it serves."""

    fingerprint: str
    version: str
    store_name: str


def data_home() -> Path:
    """The data home: ``~/.corpus-kb`` (``_setup.install_state`` convention)."""
    return _DATA_HOME if _DATA_HOME is not None else Path.home() / ".corpus-kb"


def token_path(cfg: dict[str, Any]) -> Path:
    """One token file per server port, under the data home."""
    server = cfg.get("server") if isinstance(cfg, dict) else None
    port = coerce_server_port(server if isinstance(server, dict) else {})
    return data_home() / f"server-{port}.token"


def write_token(cfg: dict[str, Any]) -> str:
    """Create the server's random token file (mode 0600) and return it.

    Every start writes a fresh token, so a stale file from a crashed
    server never authenticates a new one. Windows ignores the POSIX mode;
    the file still lands under the user profile, and the TCP endpoint is
    loopback-only.
    """
    path = token_path(cfg)
    token = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token)
    return token


def read_token(cfg: dict[str, Any]) -> str | None:
    """The server's token, or None when no readable file exists."""
    try:
        text = token_path(cfg).read_text(encoding="utf-8")
    except OSError:
        return None
    stripped = text.strip()
    return stripped or None


def _canonical_store_id(conn_str: str) -> str:
    """The id the fingerprint hashes: a resolved path or the DSN text.

    DuckDB: the resolved absolute path, slash-normalized and lowercased,
    so two spellings of one file agree. Postgres: the DSN text as the
    config resolution produced it — the digest is one-way, so no
    credential ever travels.
    """
    from corpus_kb.storage.connect import is_duckdb_dsn

    if is_duckdb_dsn(conn_str):
        from corpus_kb.storage.duckdb_support import duckdb_conn_string_to_path

        resolved = Path(duckdb_conn_string_to_path(conn_str)).resolve()
        return str(resolved).replace("\\", "/").lower()
    return conn_str


def store_fingerprint(conn_str: str) -> str:
    """SHA256 over the canonical store id; the DSN text never travels."""
    return hashlib.sha256(_canonical_store_id(conn_str).encode("utf-8")).hexdigest()


def store_name_of(conn_str: str) -> str:
    """A short name for the store: file name, or the Postgres database."""
    from corpus_kb.storage.connect import is_duckdb_dsn

    if is_duckdb_dsn(conn_str):
        from corpus_kb.storage.duckdb_support import duckdb_conn_string_to_path

        return Path(duckdb_conn_string_to_path(conn_str)).name
    tail = conn_str.rsplit("/", 1)[-1]
    return tail.split("?", 1)[0] or "postgres"


def identity_of(conn_str: str) -> ServerIdentity:
    """The identity payload facts for the store this process serves."""
    import corpus_kb

    return ServerIdentity(
        fingerprint=store_fingerprint(conn_str),
        version=corpus_kb.__version__,
        store_name=store_name_of(conn_str),
    )


def identity_response(identity: ServerIdentity | None, req_id: Any) -> dict[str, Any]:
    """The reserved ``server_info`` answer (outside the op catalogue).

    The answer carries the store fingerprint, the package version, the
    read counter, and the store name — never the DSN text. A server
    without an identity refuses (typed conflict), the same way a token
    mismatch does.
    """
    from corpus_kb.api.socket_frames import IDENTITY_REFUSAL, typed_error_frame
    from corpus_kb.utils.read_counter import read_count

    if identity is None:
        return typed_error_frame(IDENTITY_REFUSAL, req_id)
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "store_fingerprint": identity.fingerprint,
            "package_version": identity.version,
            "read_counter": read_count(),
            "store_name": identity.store_name,
        },
    }


def wired_socket_server(cfg: dict[str, Any]) -> JSONRPCServer:
    """The singleton socket server with THIS start's token and identity.

    One helper for both start wirings (Postgres and DuckDB): a fresh
    token per start (mode 0600, data home) plus the store identity, so a
    client can route by fingerprint instead of opening the store again.
    """
    from corpus_kb.api.socket import get_socket_server
    from corpus_kb.api.socket_target import resolve_socket_target
    from corpus_kb.storage.connect import config_conn_str

    token = write_token(cfg)
    return get_socket_server(
        resolve_socket_target(cfg),
        token=token,
        identity=identity_of(config_conn_str(cfg)),
    )


def refuse_unknown_payload() -> PayloadTooLargeError:
    """The typed refusal for a request line over the reader cap.

    The class is ``payload_too_large`` (the taxonomy's oversized-payload
    row) with a socket-specific remediation: the fix is a file path, not
    an upload cap.
    """
    from corpus_kb.errors import PayloadTooLargeError

    return PayloadTooLargeError(
        f"The request line is over the socket cap of {SOCKET_LINE_LIMIT} bytes.",
        remediation="Send the content as a file path instead of inline text.",
    )


__all__ = [
    "IDENTITY_METHOD",
    "SOCKET_LINE_LIMIT",
    "ServerIdentity",
    "data_home",
    "identity_of",
    "identity_response",
    "read_token",
    "refuse_unknown_payload",
    "store_fingerprint",
    "store_name_of",
    "token_path",
    "wired_socket_server",
    "write_token",
]
