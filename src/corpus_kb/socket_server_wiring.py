"""The start wiring helper for the socket server (F3a).

Both start wirings (Postgres and DuckDB) call this: a fresh token per
start (mode 0600, data home) plus the store identity, so a client can
route by fingerprint instead of opening the store again.
"""

from __future__ import annotations

from typing import Any


def wired_socket_server(cfg: dict[str, Any]):
    """The singleton socket server with THIS start's token and identity."""
    from corpus_kb.api.socket import get_socket_server
    from corpus_kb.socket_identity import identity_of, write_token
    from corpus_kb.socket_target import resolve_socket_target
    from corpus_kb.storage.connect import config_conn_str

    token = write_token(cfg)
    return get_socket_server(
        resolve_socket_target(cfg),
        token=token,
        identity=identity_of(config_conn_str(cfg)),
    )
