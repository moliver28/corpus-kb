"""The socket client (F3a): route resolution and the one-send contract.

``resolve_route`` is the shared seam helper: None means no live server
(or a Postgres store, where a second client is safe), a ``RouteTarget``
means a live same-store same-version server answered the identity
request. A mismatch is a typed refusal — never a silent in-process open.

``send_request`` sends one JSON-RPC line with the token and rebuilds the
typed error from the declared extras. There is no fall back after send.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from corpus_kb import socket_identity
from corpus_kb.errors import ConflictError, CorpusError, InternalError
from corpus_kb.socket_client import RouteTarget, resolve_route, send_request
from corpus_kb.socket_identity import (
    ServerIdentity,
    store_fingerprint,
    store_name_of,
    write_token,
)
from corpus_kb.socket_target import resolve_socket_target

DSN = "duckdb:///route-test.duckdb"


@pytest.fixture(autouse=True)
def _data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Token files land in a throwaway data home, never the real one."""
    monkeypatch.setattr(socket_identity, "_DATA_HOME", tmp_path / "data-home")
    yield


def _free_port() -> int:
    """A port where both the HTTP port and the +1000 socket port are free."""
    while True:
        with socket.socket() as first:
            first.bind(("127.0.0.1", 0))
            port = int(first.getsockname()[1])
        if sys.platform != "win32":
            return port
        if port > 64535:
            continue
        try:
            with socket.socket() as second:
                second.bind(("127.0.0.1", port + 1000))
            return port
        except OSError:
            continue


def _cfg(dsn: str | None = None, backend: str = "duckdb") -> dict[str, Any]:
    """A client-side config pointing at one store and one server port."""
    cfg: dict[str, Any] = {"server": {"port": _free_port()}}
    if dsn is not None:
        cfg["database"] = {"backend": backend, "connection_string": dsn}
    return cfg


def _identity(dsn: str, *, version: str | None = None) -> ServerIdentity:
    import corpus_kb

    return ServerIdentity(
        fingerprint=store_fingerprint(dsn),
        version=version or corpus_kb.__version__,
        store_name=store_name_of(dsn),
    )


@contextlib.asynccontextmanager
async def _live_server(
    cfg: dict[str, Any], identity: ServerIdentity | None, *, token: bool = True
) -> AsyncIterator[None]:
    """A real socket server on the endpoint the config resolves to."""
    from corpus_kb.api.socket import JSONRPCServer

    token_value = write_token(cfg) if token else None
    server = JSONRPCServer(resolve_socket_target(cfg), token=token_value, identity=identity)
    await server.start()
    try:
        yield
    finally:
        await server.stop()


async def _wait_live(cfg: dict[str, Any]) -> None:
    from corpus_kb.socket_target import _probe_live

    target = resolve_socket_target(cfg)
    for _ in range(50):
        if await _probe_live(target):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the test server never came up")


@pytest.mark.asyncio
async def test_no_live_server_answers_none() -> None:
    """With no server on the endpoint, the caller opens in-process."""
    cfg = _cfg(DSN)
    assert await resolve_route(cfg) is None


@pytest.mark.asyncio
async def test_postgres_beside_server_stays_in_process() -> None:
    """A Postgres store has no second-writer hazard: no route, no refusal.

    The live server on the endpoint is ignored for Postgres stores; the
    caller opens its own pool the way it does today.
    """
    dsn = "postgresql://owner:pw@127.0.0.1:5432/kb"
    cfg = _cfg(dsn, backend="postgres")
    async with _live_server(cfg, _identity(dsn)):
        await _wait_live(cfg)
        assert await resolve_route(cfg) is None


@pytest.mark.asyncio
async def test_matching_server_answers_route_target() -> None:
    """Same fingerprint and version: the caller routes through the server."""
    cfg = _cfg(DSN)
    async with _live_server(cfg, _identity(DSN)):
        await _wait_live(cfg)
        route = await resolve_route(cfg)
    assert isinstance(route, RouteTarget)
    assert route.endpoint == resolve_socket_target(cfg)
    assert route.token


@pytest.mark.asyncio
async def test_fingerprint_mismatch_refuses_and_names_the_store() -> None:
    """The server serves a different store: refuse, name it, never open."""
    cfg = _cfg(DSN)
    other = "duckdb:///other.duckdb"
    async with _live_server(cfg, _identity(other)):
        await _wait_live(cfg)
        with pytest.raises(ConflictError) as excinfo:
            await resolve_route(cfg)
    assert store_name_of(other) in str(excinfo.value)


@pytest.mark.asyncio
async def test_version_mismatch_refuses() -> None:
    """A different package version on the wire: refuse, name both."""
    cfg = _cfg(DSN)
    async with _live_server(cfg, _identity(DSN, version="0.0.0-other")):
        await _wait_live(cfg)
        with pytest.raises(ConflictError) as excinfo:
            await resolve_route(cfg)
    assert "0.0.0-other" in str(excinfo.value)


@pytest.mark.asyncio
async def test_server_with_unreadable_token_file_refuses() -> None:
    """A token-enforcing server whose file the client cannot read refuses.

    The client sends no token when its local file is gone; a real
    corpus-kb server answers the typed token refusal, and resolve_route
    raises it instead of routing or opening the store.
    """
    from corpus_kb.socket_identity import token_path

    cfg = _cfg(DSN)
    async with _live_server(cfg, _identity(DSN), token=True):
        await _wait_live(cfg)
        token_path(cfg).unlink()
        with pytest.raises(ConflictError):
            await resolve_route(cfg)


@pytest.mark.asyncio
async def test_identity_send_to_old_protocol_refuses() -> None:
    """A server that answers an error to server_info predates the protocol."""
    cfg = _cfg(DSN)
    async with _live_server(cfg, None, token=True):
        await _wait_live(cfg)
        with pytest.raises(ConflictError) as excinfo:
            await resolve_route(cfg)
    assert "restart" in excinfo.value.remediation.lower()


@pytest.mark.asyncio
async def test_posix_case_variant_store_refuses_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A POSIX case-variant store mismatch fails CLOSED as a typed refusal.

    Momus P2: under an identity ``normcase`` (POSIX simulation) the two
    case-variant files hash differently, so ``resolve_route`` raises the
    typed mismatch refusal instead of ever routing into the wrong store.
    """
    if sys.platform == "win32":
        pytest.skip("normcase lowercases on Windows; the match is correct there")
    import os as os_module

    monkeypatch.setattr(os_module.path, "normcase", lambda p: p)
    cfg = _cfg("duckdb:///case.duckdb")
    async with _live_server(cfg, _identity("duckdb:///Case.duckdb")):
        await _wait_live(cfg)
        with pytest.raises(ConflictError) as excinfo:
            await resolve_route(cfg)
    assert "Case.duckdb" in str(excinfo.value)


@pytest.mark.asyncio
async def test_random_listener_on_the_endpoint_answers_none() -> None:
    """A non-corpus-kb program holding the port never hijacks the CLI.

    Any service can sit on the default socket port. The identity probe
    classifies it (EOF or garbage instead of JSON-RPC) and resolve_route
    answers None, so the caller keeps today's in-process path.
    """
    cfg = _cfg(DSN)

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()  # swallow the probe's request line
        writer.write(b"HELLO NOT JSON-RPC\r\n")
        await writer.drain()
        writer.close()

    endpoint = resolve_socket_target(cfg)
    if isinstance(endpoint, int):
        server = await asyncio.start_server(_handle, host="127.0.0.1", port=endpoint)
    else:  # POSIX only (unreachable on Windows: the endpoint is an int).
        server = await asyncio.start_unix_server(_handle, path=str(endpoint))
    write_token(cfg)
    try:
        await _wait_live(cfg)
        assert await resolve_route(cfg) is None
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_silent_listener_resolves_within_the_identity_cap() -> None:
    """A listener that accepts but never answers costs only the short cap.

    Issue #671 (F3a): the identity wait was 5 s, so every CLI command on
    a port-squatted machine paused for it. The 2 s cap keeps the probe
    cheap; the 4 s bound below fails on the old value and stays clear of
    scheduling noise on a loaded machine.
    """
    cfg = _cfg(DSN)

    async def _silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()  # the probe or identity request line
        await reader.read()  # hold the line until the client gives up and closes
        writer.close()

    endpoint = resolve_socket_target(cfg)
    if isinstance(endpoint, int):
        server = await asyncio.start_server(_silent, host="127.0.0.1", port=endpoint)
    else:  # POSIX only (unreachable on Windows: the endpoint is an int).
        server = await asyncio.start_unix_server(_silent, path=str(endpoint))
    write_token(cfg)
    try:
        started = time.monotonic()
        assert await resolve_route(cfg) is None
        elapsed = time.monotonic() - started
    finally:
        server.close()
        await server.wait_closed()
    assert elapsed < 4.0  # the old 5 s wait fails here


def test_typed_rebuild_restores_class_and_remediation() -> None:
    """A typed frame rebuilds the taxonomy class: exit code and Fix line ride."""
    from corpus_kb.socket_client import typed_error_from_frame

    frame = {
        "code": -32602,
        "message": "bad input",
        "type": "validation_error",
        "remediation": "Fix the request fields. Then send the request again.",
    }
    exc = typed_error_from_frame(frame)
    assert isinstance(exc, CorpusError)
    assert exc.cli_exit == 1
    assert exc.remediation == "Fix the request fields. Then send the request again."

    config_frame = {
        "code": -32602,
        "message": "bad config",
        "type": "config_error",
        "remediation": "Set the missing setting in config.yaml. Then restart the server.",
    }
    assert typed_error_from_frame(config_frame).cli_exit == 3


def test_untyped_frame_maps_to_internal_error() -> None:
    """A frame without declared extras cannot name a class: internal."""
    from corpus_kb.socket_client import typed_error_from_frame

    exc = typed_error_from_frame({"code": -32601, "message": "Method not found"})
    assert isinstance(exc, InternalError)
    assert "Method not found" in str(exc)


@pytest.mark.asyncio
async def test_send_request_rebuilds_typed_error() -> None:
    """Over the wire, a refused request raises the taxonomy class."""
    cfg = _cfg(DSN)
    async with _live_server(cfg, _identity(DSN)):
        await _wait_live(cfg)
        target = RouteTarget(resolve_socket_target(cfg), write_token(cfg))
        with pytest.raises(ConflictError):
            await send_request(target, "list_documents", {}, timeout_s=5.0, token="wrong-token")
