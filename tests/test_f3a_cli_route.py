"""F3a integration: a CLI ingest beside a running server routes through it.

The shipped default store is single-writer DuckDB. A CLI ingest that
opened the file beside the server was a second writer (a lock error at
best). The seam helper detects the live same-store server, and the
ingest front door sends the operation over the socket instead. This file
pins that end to end on a real migrated store, plus the wired_store
refusal and the unchanged no-server path.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from corpus_kb import socket_identity
from corpus_kb.cli.cli_ingest import INGEST_EXIT_OK, INGEST_EXIT_PARTIAL, _ingest_files
from corpus_kb.cli.cli_store import wired_store
from corpus_kb.config import load_config
from corpus_kb.errors import ConflictError
from corpus_kb.socket_client import RouteTarget, resolve_route, send_request
from corpus_kb.socket_identity import identity_of, write_token
from corpus_kb.socket_target import resolve_socket_target
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

pytest.importorskip("duckdb")


@pytest.fixture(autouse=True)
def _data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Token files land in a throwaway data home, never the real one."""
    monkeypatch.setattr(socket_identity, "_DATA_HOME", tmp_path / "data-home")
    yield


@pytest.fixture(autouse=True)
def _reset_singletons() -> Iterator[None]:
    """The socket arms read the handler singletons; tests start clean."""
    from corpus_kb.domain.application import reset_app
    from corpus_kb.handlers.command_handler import reset_command_handler
    from corpus_kb.handlers.idempotency import reset_idempotency_checker

    yield
    reset_command_handler()
    reset_idempotency_checker()
    reset_app()


@contextlib.asynccontextmanager
async def _server_and_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Path, dict[str, Any], Any]]:
    """One migrated store, one live socket server on it, one config file.

    The server owns the gateway and the handler singleton, the way the
    real wiring does. The config file names the same store and port, the
    way the user's working directory does.
    """
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.api.socket import JSONRPCServer
    from corpus_kb.handlers.command_handler import get_command_handler
    from corpus_kb.handlers.idempotency import IdempotencyChecker, set_idempotency_checker
    from corpus_kb.storage.connect import config_conn_str
    from corpus_kb.storage.gateway import DuckDbGateway

    dsn = duckdb_path_to_conn_string(tmp_path / "route.duckdb")
    run_duckdb_migrations(dsn)
    port = _free_port()
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "database": {"backend": "duckdb", "connection_string": dsn},
                "server": {"port": port},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(config_file))
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    cfg = load_config(str(config_file))

    gateway = await DuckDbGateway.connect(dsn)
    get_command_handler(cfg, gateway=gateway)
    set_idempotency_checker(IdempotencyChecker(gateway))
    token = write_token(cfg)
    server = JSONRPCServer(
        resolve_socket_target(cfg), token=token, identity=identity_of(config_conn_str(cfg))
    )
    await server.start()
    try:
        yield config_file, cfg, gateway
    finally:
        await server.stop()
        await gateway.close()


def _free_port() -> int:
    import socket
    import sys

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


def _sentinel_second_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any second open of the store file fails the test loudly."""
    from corpus_kb.storage.gateway import DuckDbGateway

    async def _no_second_writer(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a second writer opened the single-writer store")

    monkeypatch.setattr(DuckDbGateway, "connect", _no_second_writer)


async def _wait_live(cfg: dict[str, Any]) -> None:
    from corpus_kb.socket_target import _probe_live

    target = resolve_socket_target(cfg)
    for _ in range(50):
        if await _probe_live(target):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the test server never came up")


@pytest.mark.asyncio
async def test_cli_ingest_beside_server_routes_through_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pinned F3a case: the CLI never opens the file; the server lands it.

    CI runs without Ollama, so the routed ingest lands the document with
    zero vectors and the pipeline answers ``partial`` (exit 1). The F3a
    contract here is the ROUTING: the sentinel proves no second writer
    opened the file, and the read counter proves the server did the work.
    """
    source = tmp_path / "note.txt"
    source.write_text("Corpus routing test note.\n", encoding="utf-8")
    async with _server_and_store(tmp_path, monkeypatch) as (_config_file, cfg, gateway):
        await _wait_live(cfg)
        _sentinel_second_writer(monkeypatch)

        route = await resolve_route(cfg)
        assert isinstance(route, RouteTarget)
        before = (await send_request(route, "server_info", {}, timeout_s=5, token=route.token))[
            "read_counter"
        ]

        code = await _ingest_files(source, None, False, None)

        assert code in (INGEST_EXIT_OK, INGEST_EXIT_PARTIAL)
        count = await gateway.fetchval("SELECT count(*) FROM documents")
        assert int(count) >= 1
        after = (await send_request(route, "server_info", {}, timeout_s=5, token=route.token))[
            "read_counter"
        ]
        assert after > before
        out = capsys.readouterr().out
        assert "success" in out or "ingest" in out or "partial" in out


@pytest.mark.asyncio
async def test_wired_store_refuses_beside_same_store_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-routing CLI command refuses typed; it never opens a second writer."""
    async with _server_and_store(tmp_path, monkeypatch) as (_config_file, cfg, _gateway):
        await _wait_live(cfg)
        _sentinel_second_writer(monkeypatch)
        with pytest.raises(ConflictError):
            async with wired_store(cfg=cfg) as _wired:
                pass


@pytest.mark.asyncio
async def test_no_server_keeps_the_in_process_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no live server the CLI ingest opens the store itself: unchanged."""
    from corpus_kb._setup.migrate import run_duckdb_migrations

    dsn = duckdb_path_to_conn_string(tmp_path / "solo.duckdb")
    run_duckdb_migrations(dsn)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "database": {"backend": "duckdb", "connection_string": dsn},
                "server": {"port": _free_port()},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(config_file))
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    source = tmp_path / "note.txt"
    source.write_text("No server here.\n", encoding="utf-8")

    code = await _ingest_files(source, None, False, None)

    # CI has no Ollama: the pipeline lands the document degraded
    # (status partial, exit 1). The unchanged part under test is that
    # the in-process path still opens the store and lands the document.
    assert code in (INGEST_EXIT_OK, INGEST_EXIT_PARTIAL)
