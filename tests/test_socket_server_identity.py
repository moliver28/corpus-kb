"""Server-side identity (F3a): token enforcement, server_info, error extras.

The reserved ``server_info`` method answers the store fingerprint, the
package version, and the read counter. It stays OUTSIDE the op catalogue
(a catalogue row would add four surfaces; the compat freeze forbids
that). The token is enforced on every request; a wrong token is a typed
refusal. The reader limit is explicit, and an over-limit line answers a
typed frame instead of dying silently.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from corpus_kb import contracts, socket_identity
from corpus_kb.api.socket import JSONRPCServer, _error
from corpus_kb.socket_identity import (
    IDENTITY_METHOD,
    SOCKET_LINE_LIMIT,
    ServerIdentity,
    store_fingerprint,
    store_name_of,
    write_token,
)

IDENTITY = ServerIdentity(
    fingerprint=store_fingerprint("duckdb:///alpha.duckdb"),
    version="9.9.9-test",
    store_name=store_name_of("duckdb:///alpha.duckdb"),
)
TOKEN = "token-abc123"


@pytest.fixture
def server() -> JSONRPCServer:
    """A token-ful server with a store identity; no listener is bound."""
    return JSONRPCServer(token=TOKEN, identity=IDENTITY)


async def _call(server: JSONRPCServer, payload: dict[str, Any]) -> dict[str, Any]:
    return await server._process_request(json.dumps(payload))


def _identity_request(req_id: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": IDENTITY_METHOD,
        "params": {},
        "token": TOKEN,
    }


async def test_server_info_answers_fingerprint_version_read_counter(
    server: JSONRPCServer,
) -> None:
    """The identity answer carries the fingerprint, the version, the reads."""
    from corpus_kb.utils import read_counter

    read_counter.reset_read_count()
    read_counter.count_read()
    read_counter.count_read()
    response = await _call(server, _identity_request())
    result = response["result"]
    assert result["store_fingerprint"] == store_fingerprint("duckdb:///alpha.duckdb")
    assert result["package_version"] == "9.9.9-test"
    assert result["read_counter"] == 2
    assert result["store_name"] == "alpha.duckdb"


async def test_wrong_token_is_a_typed_refusal(server: JSONRPCServer) -> None:
    """A wrong token refuses the request with the declared extras."""
    payload = _identity_request()
    payload["token"] = "wrong"
    response = await _call(server, payload)
    error = response["error"]
    assert error["code"] == -32002
    assert error["type"] == "conflict"
    assert error["remediation"]


async def test_missing_token_is_refused(server: JSONRPCServer) -> None:
    """A request with no token at all is refused the same way."""
    payload = _identity_request()
    del payload["token"]
    response = await _call(server, payload)
    assert response["error"]["code"] == -32002


async def test_non_string_token_is_refused(server: JSONRPCServer) -> None:
    """A non-string token member (constant-time compare) is refused."""
    payload = _identity_request()
    payload["token"] = 12345
    response = await _call(server, payload)
    assert response["error"]["code"] == -32002


async def test_correct_token_reaches_dispatch(server: JSONRPCServer) -> None:
    """A matching token passes; an unknown method still answers -32601."""
    payload = _identity_request()
    payload["method"] = "no_such_method"
    response = await _call(server, payload)
    assert response["error"]["code"] == -32601


async def test_tokenless_server_enforces_nothing() -> None:
    """A server built with no token (tests, in-process legs) never refuses."""
    bare = JSONRPCServer()
    payload = _identity_request()
    payload["method"] = "no_such_method"
    response = await _call(bare, payload)
    assert response["error"]["code"] == -32601


def test_server_info_is_outside_the_catalogue() -> None:
    """The reserved method is not an op row and not a socket arm."""
    from corpus_kb.api.socket_ops import arms

    assert IDENTITY_METHOD not in arms()
    assert all(op.name != IDENTITY_METHOD for op in contracts.OPERATIONS)


async def test_error_body_gains_declared_extras(server: JSONRPCServer) -> None:
    """A taxonomy error body carries type + remediation beside code/message."""
    payload = _identity_request()
    payload["token"] = "wrong"
    response = await _call(server, payload)
    assert set(response["error"]) == {"code", "message", "type", "remediation"}


async def test_protocol_frames_stay_minimal(server: JSONRPCServer) -> None:
    """Parse and protocol frames carry exactly code + message."""
    response = await server._process_request("{not json")
    assert set(response["error"]) == {"code", "message"}
    bad = _identity_request()
    bad["method"] = None
    frame = await _call(server, bad)
    assert set(frame["error"]) == {"code", "message"}
    assert frame["error"]["code"] == -32601


def test_error_helper_keeps_the_minimal_shape() -> None:
    """_error without extras is byte-compatible with the old frame."""
    assert _error(-32600, "Invalid JSON", req_id=None) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid JSON"},
    }


async def test_reader_limit_overrun_answers_a_typed_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line over the explicit cap answers payload_too_large, then closes."""
    import asyncio
    import sys

    from corpus_kb.socket_target import _probe_live, resolve_socket_target

    monkeypatch.setattr(socket_identity, "_DATA_HOME", tmp_path / "home")
    cfg = {"server": {"port": 18190}}
    token = write_token(cfg)
    server = JSONRPCServer(resolve_socket_target(cfg), token=token, identity=IDENTITY)
    await server.start()
    try:
        assert await _probe_live(resolve_socket_target(cfg))
        big = "x" * (SOCKET_LINE_LIMIT + 64)
        if sys.platform == "win32":
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", int(resolve_socket_target(cfg))
            )
        else:
            # POSIX endpoint is a unix socket PATH, not a TCP host.
            reader, writer = await asyncio.open_unix_connection(str(resolve_socket_target(cfg)))
        writer.write((json.dumps({"jsonrpc": "2.0", "id": 5, "method": "m"}) + big + "\n").encode())
        line = await asyncio.wait_for(reader.readline(), 5)
        writer.close()
        response = json.loads(line.decode())
        assert response["error"]["type"] == "payload_too_large"
        assert "65536" in response["error"]["message"]
    finally:
        await server.stop()


def test_taxonomy_error_exit_split_is_class_scoped() -> None:
    """One failure class = one exit: the -32602 code no longer decides it.

    The socket answers the code; the rebuilt class carries its own exit.
    Both classes ride -32602 on the wire and keep their distinct exits.
    """
    from corpus_kb.errors import ERROR_MAP, ConfigError, ValidationError

    assert ERROR_MAP["config_error"][1] == ERROR_MAP["validation_error"][1] == -32602
    assert ConfigError("x").cli_exit == 3
    assert ValidationError("x").cli_exit == 1
