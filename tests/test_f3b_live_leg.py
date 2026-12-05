"""The F3b differential parity leg: in-process vs a REAL live server.

The flagship gate (``test_surface_parity_deep.py``) owns the shared /
HTTP / socket / MCP legs. This module adds the FIFTH leg (design
section 6 F3, done-when): every catalogue operation's socket request
goes through a REAL listening server — a real socket round trip, the
pool seam pointed at the same stubbed world the flagship fixture builds
— and the routed envelope must equal the in-process one.

Pins here:

  * the differential envelope parity, per catalogue op (success);
  * ops whose live answer exceeds the pinned 64 KiB socket cap: the
    designed typed ``payload_too_large`` refusal, and the exact set of
    such ops (reviewed, never silent);
  * operations without a socket arm: expected count 0;
  * ``server_info`` never enters the parity catalogue.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

# The flagship gate's stub world: the fixture is re-exported so pytest
# resolves it for this module's parametrized leg. The helper travels too.
from test_surface_parity_deep import _assert_parity

from corpus_kb.api.socket import JSONRPCServer
from corpus_kb.contracts import OPERATIONS
from corpus_kb.contracts.model import SOCKET, Operation, surfaces_of
from corpus_kb.errors import PayloadTooLargeError
from corpus_kb.socket_client import RouteTarget, send_request
from corpus_kb.socket_target import resolve_socket_target


def free_tcp_port() -> int:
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


async def _live_roundtrip(
    ctx: dict[str, Any], method: str, params: dict[str, Any]
) -> dict[str, Any]:
    """One request through a REAL listening server; the answer envelope.

    The server binds a real endpoint and dispatches through the SAME arm
    table over the SAME stubbed pool seam (``parity_env`` injected it),
    so the routed envelope must equal the in-process one. The server is
    open (no token): identity and token cases live in the F3a files.
    """
    port = free_tcp_port()
    # The endpoint resolves per platform (unix path on posix, TCP port
    # +1000 on Windows), the same way the shipped server resolves it.
    # A raw int here binds a unix FILE on posix while the client dials
    # TCP — every round trip then refuses.
    endpoint = resolve_socket_target({"server": {"port": port}})
    live = JSONRPCServer(endpoint)
    await live.start()
    try:
        return await send_request(
            RouteTarget(endpoint, ""), method, params, timeout_s=60, token=None
        )
    finally:
        await live.stop()


# Ops the differential leg observed answering OVER the pinned 64 KiB
# socket cap (the client reader refuses first — the designed over-cap
# behavior, not a parity failure). The pin below holds this set.
_LIVE_OVER_CAP_ANSWER_OPS: set[str] = set()


@pytest.mark.parametrize("op", OPERATIONS, ids=lambda op: op.name)
async def test_live_server_envelope_parity(op: Operation, parity_env: dict[str, Any]) -> None:
    """F3b fifth leg: the live server's envelope equals the in-process one."""
    from _parity_legs import LEGS

    ctx = parity_env
    leg = LEGS[op.name]

    shared_env = await leg.shared(ctx)
    assert isinstance(shared_env, dict)
    declared_missing = sorted(set(op.envelope_keys) - set(shared_env))
    assert not declared_missing, (
        f"{op.name}: catalogue envelope keys absent on the shared leg: {declared_missing}"
    )

    method, params = leg.socket(ctx)
    keys: dict[str, set[str]] = {"shared": set(shared_env)}
    allowed: dict[str, set[str]] = {}

    # The differential leg: the same request over a real socket. An
    # answer over the pinned cap answers the designed typed over-cap
    # refusal instead; the pin below lists exactly those ops.
    try:
        answer = await _live_roundtrip(ctx, method, params)
    except PayloadTooLargeError:
        _LIVE_OVER_CAP_ANSWER_OPS.add(op.name)
    else:
        keys["live_socket"] = set(answer)
        allowed["live_socket"] = set(op.socket_extra)

    _assert_parity(op.name, keys, allowed)


def test_pinned_live_answers_over_the_socket_cap() -> None:
    """The ops whose LIVE answer exceeds the pinned 64 KiB cap: exactly these.

    The refusal is the designed transport behavior (the 64 KiB reader
    cap on both ends, conformed 2026-12-04); the list may only change
    when a register or envelope honestly outgrows the cap — reviewed,
    never silent.
    """
    assert {"analysis_select_method"} == _LIVE_OVER_CAP_ANSWER_OPS


def test_pinned_zero_operations_without_a_socket_arm() -> None:
    """The F3b pin: the operations without a socket arm list ZERO ops.

    One runtime: every catalogue operation is socket-reachable, so a CLI
    or MCP call beside the running server can route the same envelope
    through it. The dispatch table must answer a method for every socket
    surface the catalogue declares — this test LISTS the ops that lack
    one, and the expected count is 0.
    """
    from corpus_kb.api.socket_ops import arms

    table = arms()
    lacking = sorted(
        op.name
        for op in OPERATIONS
        if not any(spec.route in table for spec in surfaces_of(op, SOCKET))
    )
    assert lacking == [], f"operations without a socket arm: {lacking}"


def test_server_info_never_enters_the_parity_catalogue() -> None:
    """The reserved identity method stays outside every declared surface."""
    from corpus_kb.socket_identity import IDENTITY_METHOD

    for op in OPERATIONS:
        for spec in op.surfaces:
            assert spec.route != IDENTITY_METHOD, (
                f"{op.name}: the reserved identity method leaked into the catalogue"
            )
        assert op.name != IDENTITY_METHOD
