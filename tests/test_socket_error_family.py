"""The socket ERROR-body family contract (F3a): declared extras, no more.

The parity harness pins SUCCESS envelopes per op (``op.socket_extra``
in ``tests/test_surface_parity_deep.py``; that file is size-capped, so
the ERROR-family declaration lives here beside the frames module it
pins). The socket error body carries exactly ``code`` + ``message`` on
protocol failures, plus the DECLARED extras ``type`` + ``remediation``
on taxonomy failures — so the client rebuilds the typed error (one exit
per failure class, the Fix line on the wire). Anything else on an error
body fails this file, and the other surfaces keep their closed
envelopes (``test_error_taxonomy.py``).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from corpus_kb.api.socket import JSONRPCServer
from corpus_kb.api.socket_frames import error_frame

#: The declared socket error-body extras (the parity declaration for the
#: socket family; undeclared keys on other surfaces stay a CI failure).
SOCKET_ERROR_ALLOWED_EXTRA = frozenset({"type", "remediation"})
SOCKET_ERROR_KEYS = frozenset({"code", "message"}) | SOCKET_ERROR_ALLOWED_EXTRA


async def _taxonomy_error_frame(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One error frame from a taxonomy failure through the server."""
    import corpus_kb.api.socket_ops as socket_ops_module
    from corpus_kb.errors import NotFoundError

    async def fail(method: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotFoundError("no match")

    monkeypatch.setattr(socket_ops_module, "dispatch", fail)
    server = JSONRPCServer()
    return await server._process_request(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "any_method", "params": {}})
    )


async def test_error_family_keys_are_exactly_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A taxonomy error body is code + message + the declared extras."""
    rpc = await _taxonomy_error_frame(monkeypatch)
    assert set(rpc["error"]) == SOCKET_ERROR_KEYS
    assert rpc["error"]["type"] == "not_found"
    assert rpc["error"]["remediation"]


async def test_protocol_frames_stay_minimal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parse and protocol failures carry exactly code + message."""
    server = JSONRPCServer()
    parse = await server._process_request("{not json")
    assert set(parse["error"]) == {"code", "message"}
    rpc = await _taxonomy_error_frame(monkeypatch)
    assert rpc["id"] == 1


def test_error_frame_without_extras_is_byte_compatible() -> None:
    """error_frame without extras matches the pre-F3a frame exactly."""
    assert error_frame(-32600, "Invalid JSON", req_id=None) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid JSON"},
    }


async def test_success_envelope_keeps_its_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """Extras ride only error bodies; success frames are untouched."""
    import corpus_kb.api.socket_ops as socket_ops_module

    async def ok(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"status": "success"}

    monkeypatch.setattr(socket_ops_module, "dispatch", ok)
    server = JSONRPCServer()
    rpc = await server._process_request(
        json.dumps({"jsonrpc": "2.0", "id": 9, "method": "any_method", "params": {}})
    )
    assert rpc == {"jsonrpc": "2.0", "id": 9, "result": {"status": "success"}}
