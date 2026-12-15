"""Socket adapter — JSON-RPC 2.0 over Unix socket / Windows named pipe.

Newline-delimited JSON-RPC 2.0 protocol: one JSON object per line, each
way. Error codes: -32600 invalid request, -32601 method not found,
-32602 invalid params, -32001 not found, -32002 conflict, -32003
database unavailable, -32004 migration missing, -32005 dependency
missing, -32603 internal error. Every ``CorpusError`` subclass answers
its own ``socket_code`` (issue #304); plain exceptions stay -32603.

F3a: taxonomy error bodies carry the declared extras ``type`` and
``remediation`` (``corpus_kb/socket_frames.py``), so a client rebuilds the
typed failure — one exit per class, the Fix line on the wire. The reader
cap is ``SOCKET_LINE_LIMIT`` (64 KiB) on both ends; an over-limit line
answers a typed ``payload_too_large`` frame. The per-request TOKEN is
enforced only on servers started with one (constant-time compare), and
the reserved ``server_info`` method answers the store fingerprint,
version, read counter, and store name OUTSIDE the op catalogue.

The endpoint (issue #348) lives in ``corpus_kb/socket_target.py``, the
identity facts in ``corpus_kb/socket_identity.py``, the wire frames in
``corpus_kb/socket_frames.py``, the client in ``corpus_kb/socket_client.py``;
the method table (one arm per catalogue operation) in ``api/socket_ops.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import sys
from pathlib import Path
from typing import Any

from corpus_kb.api.socket_ops import MethodNotFoundError
from corpus_kb.errors import ConflictError, CorpusError
from corpus_kb.socket_frames import (
    TOKEN_REFUSAL,
    error_frame,
    overrun_error_frame,
    typed_error_frame,
)
from corpus_kb.socket_identity import (
    IDENTITY_METHOD,
    SOCKET_LINE_LIMIT,
    ServerIdentity,
    identity_response,
)
from corpus_kb.socket_target import _probe_live

_error = error_frame  # backward-compatible names (harnesses import here)
_typed_error = typed_error_frame

logger = logging.getLogger(__name__)

# Caller-input taxonomy classes log at WARNING; server-side classes log
# at ERROR (momus fold, PR #308). The split rides the wire code, so the
# level and the client-visible code can not drift apart.
_CALLER_INPUT_CODES = frozenset({-32602, -32001})

# Platform-specific socket path
if sys.platform == "win32":
    DEFAULT_SOCKET_PATH = r"\\.\pipe\corpus-kb"
else:
    DEFAULT_SOCKET_PATH = "/tmp/corpus-kb.sock"


class JSONRPCServer:
    """JSON-RPC 2.0 server over Unix socket / named pipe.

    ``socket_path`` is the resolved endpoint from
    :func:`corpus_kb.socket_target.resolve_socket_target`: a unix
    socket file path (POSIX) or a TCP port number (Windows). A bare
    construction — in-process test legs — enforces nothing.
    """

    def __init__(
        self,
        socket_path: str | int = DEFAULT_SOCKET_PATH,
        *,
        token: str | None = None,
        identity: ServerIdentity | None = None,
    ) -> None:
        self._socket_path = socket_path
        self._token = token
        self._identity = identity
        self._running = False
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        """Start listening; refuse (typed) when another server answers."""
        self._running = True

        if sys.platform == "win32":
            # Windows listens on a TCP localhost port; the resolved target is
            # that port (int), derived as --port + 1000 unless the caller set
            # server.socket_port explicitly. A bare str keeps port 8011.
            port = self._socket_path if isinstance(self._socket_path, int) else 8011
            if await _probe_live(port):
                raise ConflictError(
                    f"Something is already listening on TCP port {port} — it may not be "
                    "a Corpus-KB server (this JSON-RPC port derives from --port + 1000 "
                    "unless server.socket_port is set; unrelated programs commonly hold "
                    "the derived port). Stop that program, set server.socket_port, or "
                    "run this server on a different --port."
                )
            logger.info("Socket server starting on TCP port: %d", port)
            try:
                self._server = await asyncio.start_server(
                    self._handle_client,
                    host="127.0.0.1",
                    port=port,
                    limit=SOCKET_LINE_LIMIT,
                )
            except OSError as exc:
                raise ConflictError(
                    f"Cannot listen on TCP port {port}: {exc}. "
                    "Stop the program that holds it, or run on a different --port."
                ) from exc
        else:
            # Unix socket
            socket_path = Path(str(self._socket_path))
            if socket_path.exists():
                if await _probe_live(str(socket_path)):
                    raise ConflictError(
                        f"Another Corpus-KB server is already listening on {socket_path}. "
                        "Stop it, or run this server on a different --port."
                    )
                # No live server answered: the file is stale wreckage from
                # a crashed process. Safe to remove and rebind.
                socket_path.unlink()
            logger.info("Socket server starting on: %s", self._socket_path)
            self._server = await asyncio.start_unix_server(
                self._handle_client, path=str(socket_path), limit=SOCKET_LINE_LIMIT
            )

        logger.info("Socket server listening")

    async def stop(self) -> None:
        """Stop the server."""
        self._running = False
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            logger.info("Socket server stopped")

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle a single client connection."""
        try:
            while self._running:
                try:
                    line = await reader.readline()
                except ValueError:
                    # The explicit reader cap is met: answer one typed
                    # frame, then close. The stream past an overrun line
                    # is not recoverable.
                    writer.write((json.dumps(overrun_error_frame()) + "\n").encode())
                    await writer.drain()
                    break
                if not line:
                    break

                response = await self._process_request(line.decode().strip())
                writer.write((json.dumps(response) + "\n").encode())
                await writer.drain()
        except Exception as exc:
            logger.error("Socket client error: %s", exc)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _process_request(self, raw: str) -> dict[str, Any]:
        """Process a single JSON-RPC request."""
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            return _error(-32600, "Invalid JSON", req_id=None)

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        if not self._token_ok(req):
            return typed_error_frame(TOKEN_REFUSAL, req_id)

        if method == IDENTITY_METHOD:
            return identity_response(self._identity, req_id)

        if not method:
            return error_frame(-32601, "Method not found", req_id)

        try:
            result = await self._dispatch(method, params)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except MethodNotFoundError:
            # Same error an absent method gets: unknown methods must map to
            # -32601 (Method not found), never to -32603 (internal error).
            return _error(-32601, "Method not found", req_id)
        except CorpusError as exc:
            # Issue #304: every taxonomy class answers its own socket code.
            # One failure class maps to one code (the ERROR_MAP contract).
            # Caller-input classes answer -32602 (issue #238 contract).
            if exc.socket_code in _CALLER_INPUT_CODES:
                logger.warning("RPC method %s rejected: %s", method, exc)
            else:
                logger.error("RPC method %s failed: %s", method, exc)
            return _typed_error(exc, req_id)
        except Exception as exc:
            logger.error("RPC method %s failed: %s", method, exc)
            return _error(-32603, str(exc), req_id)

    def _token_ok(self, req: dict[str, Any]) -> bool:
        """True when the request carries this server's token (None = open)."""
        if self._token is None:
            return True
        presented = req.get("token")
        return isinstance(presented, str) and hmac.compare_digest(presented, self._token)

    async def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Dispatch one RPC method through the shared arm table."""
        from corpus_kb.api.socket_ops import dispatch

        return await dispatch(method, params)


# Singleton

_socket_server: JSONRPCServer | None = None


def get_socket_server(
    socket_path: str | int = DEFAULT_SOCKET_PATH,
    *,
    token: str | None = None,
    identity: ServerIdentity | None = None,
) -> JSONRPCServer:
    global _socket_server
    if _socket_server is None:
        _socket_server = JSONRPCServer(socket_path, token=token, identity=identity)
    return _socket_server


def reset_socket_server() -> None:
    global _socket_server
    _socket_server = None
