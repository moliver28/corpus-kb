"""F3b integration: routing cases beside a live server, end to end.

The differential parity leg in ``test_surface_parity_deep.py`` proves
envelope equality for every catalogue op. This file pins the ROUTING
cases on real migrated DuckDB stores and real listening servers:

  * a CLI ``flow`` command routes beside the server: the envelope comes
    back over the socket, the read counter moves, and the client-side
    pool seam never opens;
  * an MCP session routes the same way (``build_mcp_server(route=...)``);
  * two stores in two working directories: the client routes to the
    right one and refuses the wrong one typed;
  * the 64 KiB cap: a line at the boundary passes, an over-cap line
    answers the typed ``payload_too_large`` frame (server reader), and
    the client refuses its own over-cap request before any bytes move;
  * a listener without the right token is refused typed;
  * a hung server answers a typed timeout that names the endpoint;
  * a server-side taxonomy failure keeps ``type`` + ``remediation`` on
    the wire, and the CLI prints the ``Fix:`` line and exits with the
    class's exit code.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from corpus_kb import socket_identity
from corpus_kb.api.socket import JSONRPCServer
from corpus_kb.errors import (
    ConflictError,
    CorpusError,
    DatabaseUnavailableError,
    PayloadTooLargeError,
)
from corpus_kb.mcp_server import build_mcp_server
from corpus_kb.socket_client import RouteTarget, resolve_route, send_request
from corpus_kb.socket_identity import SOCKET_LINE_LIMIT, identity_of, write_token
from corpus_kb.socket_target import _probe_live, resolve_socket_target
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


@pytest.fixture(autouse=True)
def _no_database_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI exports a postgres DSN; these tests own their DuckDB configs.

    ``load_config`` ranks the env var over the config file, so a leaked
    ``CORPUS_KB_DATABASE_URL`` flips every routing decision to a store
    the tests never built. F3a's own route tests drop the same var.
    """
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)


async def _close_research_pool() -> None:
    """Close the arms' shared store singleton; release the file lock."""
    from corpus_kb.api.research_http import research_pool, set_research_pool

    pool = await research_pool()
    set_research_pool(None)
    close = getattr(pool, "close", None)
    if close is not None:
        result = close()
        if asyncio.iscoroutine(result):
            await result


async def _wait_live(cfg: dict[str, Any]) -> None:
    target = resolve_socket_target(cfg)
    for _ in range(50):
        if await _probe_live(target):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the test server never came up")


async def _raw_connect(target: str | int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """One raw connection to the resolved endpoint (no client-side cap)."""
    if isinstance(target, int) or sys.platform == "win32":
        return await asyncio.open_connection("127.0.0.1", int(target))
    return await asyncio.open_unix_connection(str(target))


@contextlib.asynccontextmanager
async def _store_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str = "route",
) -> AsyncIterator[tuple[dict[str, Any], Any]]:
    """One migrated DuckDB store, one live tokened server, one config.

    The config file names the store and the port the way the user's
    working directory does. Yields the config dict and the gateway; the
    socket endpoint derives from the config's server port.
    """
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.handlers.command_handler import get_command_handler
    from corpus_kb.handlers.idempotency import IdempotencyChecker, set_idempotency_checker
    from corpus_kb.storage.connect import config_conn_str
    from corpus_kb.storage.gateway import DuckDbGateway

    dsn = duckdb_path_to_conn_string(tmp_path / f"{name}.duckdb")
    run_duckdb_migrations(dsn)
    port = _free_port()
    config_file = tmp_path / f"config-{name}.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "database": {"backend": "duckdb", "connection_string": dsn},
                "server": {"port": port},
            }
        ),
        encoding="utf-8",
    )
    cfg: dict[str, Any] = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    gateway = await DuckDbGateway.connect(dsn)
    get_command_handler(cfg, gateway=gateway)
    set_idempotency_checker(IdempotencyChecker(gateway))
    token = write_token(cfg)
    server = JSONRPCServer(
        resolve_socket_target(cfg), token=token, identity=identity_of(config_conn_str(cfg))
    )
    await server.start()
    try:
        yield cfg, gateway
    finally:
        await server.stop()
        await gateway.close()


@contextlib.asynccontextmanager
async def _bare_server(token: str | None = None) -> AsyncIterator[str | int]:
    """One live JSON-RPC server, no identity: open with a token if given."""
    cfg: dict[str, Any] = {"server": {"port": _free_port()}}
    server = JSONRPCServer(resolve_socket_target(cfg), token=token)
    await server.start()
    try:
        yield resolve_socket_target(cfg)
    finally:
        await server.stop()


def _free_port() -> int:
    """One free loopback TCP port (the Windows +1000 guard included)."""
    import socket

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


async def _read_counter(cfg: dict[str, Any]) -> int:
    """The server's read counter through the reserved identity method."""
    route = await resolve_route(cfg)
    assert route is not None
    answer = await send_request(route, "server_info", {}, timeout_s=10, token=route.token)
    return int(answer["read_counter"])


# ---------------------------------------------------------------------------
# Beside-server success: the CLI flow runner and the MCP session route
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_flow_command_routes_beside_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A flow() command beside the server: routed envelope, zero local opens.

    The client-side pool seam is a sentinel: the routed flow must never
    call it. The read counter proves the server did the work.
    """
    from corpus_kb.api.research_http import set_research_pool
    from corpus_kb.cli._plumbing import flow

    async with _store_server(tmp_path, monkeypatch) as (cfg, _gateway):
        monkeypatch.setenv("CORPUS_KB_CONFIG", str(tmp_path / "config-route.yaml"))
        await _wait_live(cfg)
        set_research_pool(None)

        async def _no_client_open(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("the routed flow opened the store client-side")

        monkeypatch.setattr("corpus_kb.cli.cli_ingest._open_pool", _no_client_open)

        before = await _read_counter(cfg)
        code = await flow(
            "statements_tools",
            "statements_list",
            {"limit": 5},
            True,
            lambda result, _json: print(json.dumps(result, indent=2, default=str)),
        )
        after = await _read_counter(cfg)

        assert code == 0
        assert after > before
        assert '"status": "success"' in capsys.readouterr().out
        await _close_research_pool()


@pytest.mark.asyncio
async def test_flow_command_with_no_server_stays_in_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No server: the same flow command opens in-process, unchanged."""
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.cli import cli_ingest
    from corpus_kb.cli._plumbing import flow

    dsn = duckdb_path_to_conn_string(tmp_path / "solo.duckdb")
    run_duckdb_migrations(dsn)
    config_file = tmp_path / "config-solo.yaml"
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

    real_open = cli_ingest._open_pool
    opens: list[int] = []

    async def _counting_open(cfg: dict[str, object]) -> Any:
        opens.append(1)
        return await real_open(cfg)

    monkeypatch.setattr("corpus_kb.cli.cli_ingest._open_pool", _counting_open)
    code = await flow(
        "statements_tools",
        "statements_list",
        {"limit": 5},
        True,
        lambda result, _json: None,
    )
    assert code == 0
    assert opens == [1]


@pytest.mark.asyncio
async def test_flow_failure_shape_is_the_same_routed_or_in_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One typed failure prints the same ERROR/Fix pair with or without a server."""
    from corpus_kb.cli import _plumbing, cli_ingest
    from corpus_kb.cli._plumbing import flow
    from corpus_kb.errors import ConfigError

    failure = ConfigError(
        "Embedding width 2560 does not fit the embedding column (4 dimensions stored).",
        remediation="Set embedding.dimensions to 4, then run again.",
    )

    class _Pool:
        async def close(self) -> None:
            return None

    async def _open(_cfg: dict[str, object]) -> _Pool:
        return _Pool()

    async def _fail(_pool: object, _cfg: dict[str, object], **_kwargs: object) -> dict[str, object]:
        raise failure

    monkeypatch.setattr(cli_ingest, "_load_config", lambda: {})
    monkeypatch.setattr(cli_ingest, "_open_pool", _open)
    monkeypatch.setattr("corpus_kb.tools.statements_tools.statements_list", _fail)

    async def _no_route(_cfg: dict[str, object], _op: str, _kwargs: dict[str, object]) -> None:
        return None

    monkeypatch.setattr(_plumbing, "_routed_result", _no_route)
    await flow("statements_tools", "statements_list", {}, True, lambda _r, _j: None)
    in_process = capsys.readouterr().out

    async def _raise_route(_cfg: dict[str, object], _op: str, _kwargs: dict[str, object]) -> None:
        raise failure

    monkeypatch.setattr(_plumbing, "_routed_result", _raise_route)
    await flow("statements_tools", "statements_list", {}, True, lambda _r, _j: None)
    routed = capsys.readouterr().out

    assert in_process == routed


@pytest.mark.asyncio
async def test_socket_upload_arm_closes_its_file_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The socket upload arm closes the file source it opened, even on failure."""
    from corpus_kb.api import _socket_lifecycle_arms as arms
    from corpus_kb.tools import ingest_upload_tools

    payload = tmp_path / "upload.txt"
    payload.write_text("hello", encoding="utf-8")
    opened: list[object] = []

    async def _fail(
        source: ingest_upload_tools.UploadSource, _pool: object, **_kwargs: object
    ) -> dict[str, object]:
        assert await source.read(4) == b"hell"
        opened.append(source._handle)
        raise RuntimeError("boom")

    async def _pool() -> object:
        return object()

    monkeypatch.setattr(ingest_upload_tools, "ingest_upload", _fail)
    monkeypatch.setattr("corpus_kb.api.research_http.research_pool", _pool)

    with pytest.raises(RuntimeError):
        await arms._ingest_upload({"file_path": str(payload)}, "tenant")

    assert opened[0] is not None and opened[0].closed


@pytest.mark.asyncio
async def test_mcp_session_routes_beside_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An MCP session beside the server: tool calls forward, pool is None.

    The routed session is built with no pool at all — the tool call can
    only answer through the socket. The read counter proves it.
    """
    from mcp.client._memory import InMemoryTransport
    from mcp.client.session import ClientSession

    from corpus_kb.api.research_http import set_research_pool

    async with _store_server(tmp_path, monkeypatch) as (cfg, _gateway):
        monkeypatch.setenv("CORPUS_KB_CONFIG", str(tmp_path / "config-route.yaml"))
        await _wait_live(cfg)
        set_research_pool(None)
        route = await resolve_route(cfg)
        assert route is not None
        before = await _read_counter(cfg)

        routed = build_mcp_server(None, cfg, route=route)
        transport = InMemoryTransport(routed)
        async with (
            transport as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            result = await session.call_tool("statements_list", {"limit": 5})
        after = await _read_counter(cfg)

        assert not result.is_error, result.content[0].text
        envelope = json.loads(result.content[0].text)
        assert envelope["status"] == "success"
        assert after > before
        await _close_research_pool()


@pytest.mark.asyncio
async def test_mcp_tool_without_socket_arm_refuses_typed() -> None:
    """A registry tool with no socket arm refuses typed per call."""
    from corpus_kb.mcp_route import forward_tool_call

    route = RouteTarget(1, "")
    with pytest.raises(ConflictError) as excinfo:
        await forward_tool_call("doctor", route, {})
    assert excinfo.value.remediation


@pytest.mark.asyncio
async def test_demo_kb_routes_beside_server_and_never_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1 pin: demo-kb beside the server routes; the fallback refuses typed.

    The client-side open seam is a sentinel: the routed demo load must
    never call ``demo_kb._open_pool``. The read counter proves the
    server did the work. And the store-opener itself refuses typed in
    front of the open, so the raw single-writer lock error is gone.
    """
    from corpus_kb.api.research_http import set_research_pool
    from corpus_kb.cli.cli_demo_kb import _load_envelope
    from corpus_kb.demo_kb import _open_pool
    from corpus_kb.storage.gateway import DuckDbGateway

    async with _store_server(tmp_path, monkeypatch) as (cfg, _gateway):
        # A dead embedding endpoint pins the demo load to the degraded
        # zero-vector path: fast and deterministic (CI has no Ollama).
        cfg["embedding"] = {
            "provider": "ollama",
            "base_url": "http://127.0.0.1:9",
            "model": cfg.get("embedding", {}).get("model", "qwen3-embedding:4b"),
        }
        (tmp_path / "config-route.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
        monkeypatch.setenv("CORPUS_KB_CONFIG", str(tmp_path / "config-route.yaml"))
        await _wait_live(cfg)
        set_research_pool(None)

        async def _no_client_open(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("the routed demo load opened the store client-side")

        monkeypatch.setattr("corpus_kb.demo_kb._open_pool", _no_client_open)

        route = await resolve_route(cfg)
        assert route is not None
        before = await _read_counter(cfg)
        envelope = await _load_envelope(cfg, route)
        after = await _read_counter(cfg)

        assert envelope["status"] == "success"
        assert after > before

        # The opener itself refuses typed in front of the open (the
        # un-routed path can never reach the raw lock error).
        async def _no_open_ever(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("the refusal did not precede the open")

        monkeypatch.setattr(DuckDbGateway, "connect", _no_open_ever)
        with pytest.raises(ConflictError):
            await _open_pool(cfg)
        await _close_research_pool()


@pytest.mark.asyncio
async def test_direct_site_command_refuses_beside_server_without_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A direct-site command (its own _open_pool flow) refuses typed.

    The F3b seam lives in ``cli_ingest._open_pool`` — the canonical open
    for the direct-site commands. Beside a live same-store server the
    refusal fires BEFORE any file opens: zero direct opens survive,
    routed or refused.
    """
    from corpus_kb.cli.cli_ingest import _status_flow
    from corpus_kb.storage.gateway import DuckDbGateway

    async with _store_server(tmp_path, monkeypatch) as (cfg, _gateway):
        monkeypatch.setenv("CORPUS_KB_CONFIG", str(tmp_path / "config-route.yaml"))
        await _wait_live(cfg)

        async def _no_second_writer(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("a second writer opened the single-writer store")

        monkeypatch.setattr(DuckDbGateway, "connect", _no_second_writer)
        with pytest.raises(ConflictError):
            await _status_flow(5, True, None)


def test_help_tree_is_intact() -> None:
    """With no server involved, the CLI help tree stays the app's own."""
    from typer.testing import CliRunner

    from corpus_kb.cli import app

    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "statements-list" in result.output
    assert "models" in result.output


# ---------------------------------------------------------------------------
# Two stores, two working directories: route right, refuse wrong
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_stores_route_to_the_right_one_and_refuse_the_wrong_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two stores in two directories: identity picks the right server."""
    dir_a = tmp_path / "study-a"
    dir_b = tmp_path / "study-b"
    dir_a.mkdir()
    dir_b.mkdir()
    async with (
        _store_server(dir_a, monkeypatch, name="alpha") as (cfg_a, _gw_a),
        _store_server(dir_b, monkeypatch, name="beta") as (cfg_b, _gw_b),
    ):
        monkeypatch.setenv("CORPUS_KB_CONFIG", str(dir_a / "config-alpha.yaml"))
        await _wait_live(cfg_a)
        await _wait_live(cfg_b)

        # The right one: client A routes to server A (identity verified)
        # and a real op send answers through it.
        route_a = await resolve_route(cfg_a)
        assert route_a is not None
        answer = await send_request(
            route_a,
            "statements_list",
            {"limit": 5},
            timeout_s=30,
            token=route_a.token,
        )
        assert answer["status"] == "success"

        # The wrong one: A's store id against B's endpoint mismatches the
        # fingerprint and refuses typed, naming the server's store.
        wrong: dict[str, Any] = dict(cfg_a)
        wrong["server"] = {"port": cfg_b["server"]["port"]}
        with pytest.raises(ConflictError) as excinfo:
            await resolve_route(wrong)
        message = str(excinfo.value)
        assert "beta.duckdb" in message


# ---------------------------------------------------------------------------
# The 64 KiB cap: boundary passes, over-cap refuses typed
# ---------------------------------------------------------------------------


def _padded_request(pad_to: int) -> bytes:
    """One JSON-RPC line padded with a ``pad`` member to ``pad_to`` bytes."""
    base: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "no_such_method",
        "params": {"pad": "x"},
    }
    one = len(json.dumps(base).encode("utf-8"))
    pad_len = 1 + (pad_to - 1 - one)
    assert pad_len >= 1
    request = dict(base, params={"pad": "x" * pad_len})
    out = json.dumps(request).encode("utf-8") + b"\n"
    assert len(out) == pad_to, (len(out), pad_to)
    return out


@pytest.mark.asyncio
async def test_line_at_the_cap_boundary_passes() -> None:
    """A request line of exactly SOCKET_LINE_LIMIT bytes answers normally."""
    async with _bare_server() as target:
        reader, writer = await _raw_connect(target)
        writer.write(_padded_request(SOCKET_LINE_LIMIT))
        await writer.drain()
        answer = await asyncio.wait_for(reader.readline(), 10)
        frame = json.loads(answer.decode())
        assert frame["error"]["code"] == -32601  # method not found: it parsed
        writer.close()


@pytest.mark.asyncio
async def test_over_cap_line_answers_typed_frame() -> None:
    """A line over the cap answers the typed payload_too_large frame."""
    async with _bare_server() as target:
        reader, writer = await _raw_connect(target)
        writer.write(_padded_request(SOCKET_LINE_LIMIT + 64))
        await writer.drain()
        answer = await asyncio.wait_for(reader.readline(), 10)
        frame = json.loads(answer.decode())
        assert frame["error"]["type"] == "payload_too_large"
        assert "file path" in frame["error"]["remediation"]
        writer.close()


@pytest.mark.asyncio
async def test_client_refuses_over_cap_request_before_sending() -> None:
    """The client's own cap refuses the request before any bytes move."""
    async with _bare_server() as target:
        big = {"text": "x" * (SOCKET_LINE_LIMIT + 1)}
        with pytest.raises(CorpusError) as excinfo:
            await send_request(RouteTarget(target, ""), "ingest_text", big, timeout_s=10)
        assert "over the socket cap" in str(excinfo.value)
        assert "file path" in str(excinfo.value.remediation)


@pytest.mark.asyncio
async def test_client_sends_a_request_line_at_the_cap_boundary() -> None:
    """A request line of exactly SOCKET_LINE_LIMIT bytes is sent, not refused.

    The server parses an exactly-limit line (the boundary test above), so
    the client's pre-send check is a ``>`` cap, not a ``>=`` one: the
    boundary payload is legal on both ends.
    """
    async with _bare_server() as target:
        base: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "no_such_method",
            "params": {"pad": ""},
        }
        pad = SOCKET_LINE_LIMIT - len(json.dumps(base).encode("utf-8"))
        assert pad >= 1
        params = {"pad": "x" * pad}
        line = json.dumps(dict(base, params=params)).encode("utf-8")
        assert len(line) == SOCKET_LINE_LIMIT
        with pytest.raises(CorpusError) as excinfo:
            await send_request(RouteTarget(target, ""), "no_such_method", params, timeout_s=10)
        assert not isinstance(excinfo.value, PayloadTooLargeError)


# ---------------------------------------------------------------------------
# Token refusal and the hung-server timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrong_token_is_refused_typed_over_the_socket() -> None:
    """A live server refuses every request whose token does not match."""
    async with _bare_server(token="right-token") as target:
        with pytest.raises(CorpusError) as excinfo:
            await send_request(
                RouteTarget(target, ""), "server_info", {}, timeout_s=10, token="wrong-token"
            )
        assert excinfo.value.socket_code == -32002
        assert excinfo.value.remediation


@pytest.mark.asyncio
async def test_hung_server_answers_a_typed_timeout() -> None:
    """A server that accepts and never answers: typed timeout, named endpoint."""

    async def _hang(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()  # consume the request; never answer
        await reader.read()  # hold the line until the client goes away
        writer.close()

    port = _free_port()
    hang_server = await asyncio.start_server(_hang, host="127.0.0.1", port=port)
    try:
        with pytest.raises(DatabaseUnavailableError) as excinfo:
            await send_request(RouteTarget(port, ""), "server_info", {}, timeout_s=0.3, token=None)
        message = str(excinfo.value)
        assert str(port) in message
        assert "did not answer in time" in message
        assert excinfo.value.cli_exit == 3
    finally:
        hang_server.close()
        await hang_server.wait_closed()


# ---------------------------------------------------------------------------
# Error extras and exit codes survive the socket
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_failure_keeps_type_fix_and_exit_over_the_socket(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Two typed server failures: type + remediation on the wire; Fix + exit.

    Two failure CLASSES prove one class keeps one exit over the socket:
    the token refusal rebuilds ConflictError (exit 3), a bad parameter
    rebuilds ValidationError (exit 1). The CLI layer prints ERROR and the
    class's ``Fix:`` line either way.
    """
    from corpus_kb.api.research_http import set_research_pool
    from corpus_kb.cli.cli_ingest_route import _refused
    from corpus_kb.errors import ERROR_MAP, ValidationError

    async with _bare_server(token="right-token") as target:
        with pytest.raises(ConflictError) as refused:
            await send_request(
                RouteTarget(target, ""), "server_info", {}, timeout_s=10, token="wrong-token"
            )

    conflict = refused.value
    _status, socket_code, conflict_exit = ERROR_MAP["conflict"]
    assert conflict.socket_code == socket_code
    assert conflict.remediation
    assert conflict.cli_exit == conflict_exit
    assert conflict_exit == 3

    # A caller-input failure: a DIFFERENT class, a DIFFERENT exit.
    set_research_pool(object())  # the arm's pool fetch; coercion raises first
    try:
        async with _bare_server() as target:
            with pytest.raises(ValidationError) as bad_param:
                await send_request(
                    RouteTarget(target, ""),
                    "statements_list",
                    {"limit": "not-a-number"},
                    timeout_s=10,
                )
    finally:
        set_research_pool(None)

    validation = bad_param.value
    _status, validation_socket, validation_exit = ERROR_MAP["validation_error"]
    assert validation.socket_code == validation_socket
    assert validation_socket == -32602
    assert validation.cli_exit == validation_exit
    assert validation_exit == 1

    for exc, expected in ((conflict, conflict_exit), (validation, validation_exit)):
        assert _refused(exc) == expected
    out = capsys.readouterr().out
    assert out.count("ERROR:") == 2
    assert out.count("Fix:") == 2
