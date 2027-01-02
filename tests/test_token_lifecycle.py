"""Socket token lifecycle regressions (RED-A-05).

A server only publishes its token file AFTER it owns the endpoint, so a
losing starter never overwrites the live server's token. The write safety
itself (symlink refusal, 0600, 0700 data home) is pinned in
``test_token_write_safety.py``.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from corpus_kb import socket_identity
from corpus_kb.api.socket import JSONRPCServer
from corpus_kb.errors import ConflictError
from corpus_kb.socket_client import RouteTarget, send_request
from corpus_kb.socket_identity import identity_of, new_token, token_path
from corpus_kb.socket_target import resolve_socket_target


def _free_port() -> int:
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if sys.platform != "win32":
            return port
        if port <= 64535:
            with socket.socket() as second:
                try:
                    second.bind(("127.0.0.1", port + 1000))
                except OSError:
                    continue
            return port


def _cfg() -> dict[str, Any]:
    cfg: dict[str, Any] = {"server": {"port": _free_port()}}
    if sys.platform != "win32":
        cfg["server"]["socket_path"] = f"/tmp/ckb-{uuid.uuid4().hex[:12]}.sock"
    return cfg


async def test_losing_server_start_keeps_live_token_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(socket_identity, "_DATA_HOME", home)
    cfg = _cfg()
    target = resolve_socket_target(cfg)
    identity = identity_of("duckdb:///alpha.duckdb")
    token_one = new_token()
    first = JSONRPCServer(target, token=token_one, identity=identity, token_cfg=cfg)
    await first.start()
    try:
        live_token = token_path(cfg).read_text(encoding="utf-8").strip()
        assert live_token == token_one
        second = JSONRPCServer(target, token=new_token(), identity=identity, token_cfg=cfg)
        with pytest.raises(ConflictError):
            await second.start()
        assert token_path(cfg).read_text(encoding="utf-8").strip() == token_one
        answer = await send_request(
            RouteTarget(target, live_token), "server_info", {}, token=live_token
        )
        assert answer["package_version"]
    finally:
        await first.stop()
        if isinstance(target, str):
            Path(target).unlink(missing_ok=True)


async def test_concurrent_server_starts_never_overwrite_winner_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(socket_identity, "_DATA_HOME", home)
    cfg = _cfg()
    target = resolve_socket_target(cfg)
    identity = identity_of("duckdb:///beta.duckdb")
    token_a = new_token()
    token_b = new_token()
    first = JSONRPCServer(target, token=token_a, identity=identity, token_cfg=cfg)
    second = JSONRPCServer(target, token=token_b, identity=identity, token_cfg=cfg)
    results = await asyncio.gather(first.start(), second.start(), return_exceptions=True)
    try:
        successes = [
            server
            for server, result in zip((first, second), results, strict=True)
            if result is None
        ]
        conflicts = [result for result in results if isinstance(result, ConflictError)]
        assert len(successes) == 1
        assert len(conflicts) == 1
        winner = successes[0]
        expected = token_a if winner is first else token_b
        assert token_path(cfg).read_text(encoding="utf-8").strip() == expected
        answer = await send_request(
            RouteTarget(target, expected), "server_info", {}, token=expected
        )
        assert answer["package_version"]
    finally:
        await first.stop()
        await second.stop()
        if isinstance(target, str):
            Path(target).unlink(missing_ok=True)
