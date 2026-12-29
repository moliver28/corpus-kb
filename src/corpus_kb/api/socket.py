"""Socket adapter — JSON-RPC 2.0 over Unix socket / Windows named pipe.

Newline-delimited JSON-RPC 2.0: one JSON object per line. Error codes:
-32600 invalid request, -32601 method not found, -32602 invalid params,
-32001 not found, -32002 conflict, -32003 database unavailable, -32004
migration missing, -32005 dependency missing, -32603 internal error. Every
``CorpusError`` answers its own ``socket_code``; plain exceptions stay -32603.

F3a taxonomy frames carry ``type`` and ``remediation``. The reader cap is
``SOCKET_LINE_LIMIT`` (64 KiB); an over-limit line gets a typed
``payload_too_large`` frame. The per-request TOKEN is enforced only on
servers started with one (constant-time compare), and ``server_info``
answers the identity OUTSIDE the op catalogue.

The endpoint lives in ``socket_target.py``, identity in ``socket_identity.py``,
wire frames in ``socket_frames.py``, the client in ``socket_client.py``, and
the method table in ``api/socket_ops.py``.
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

# Caller-input codes log at WARNING; server-side codes log at ERROR (PR #308).
_CALLER_INPUT_CODES = frozenset({-32602, -32001})

# Platform-specific socket path
if sys.platform == "win32":
    DEFAULT_SOCKET_PATH = r"\\.\pipe\corpus-kb"
else:
    DEFAULT_SOCKET_PATH = "/tmp/corpus-kb.sock"


class JSONRPCServer:
    """JSON-RPC 2.0 server over Unix socket / named pipe.

    ``socket_path`` is the resolved endpoint: a unix socket path (POSIX)
    or a TCP port (Windows). A bare construction enforces nothing.
    """

    def __init__(
        self,
        socket_path: str | int = DEFAULT_SOCKET_PATH,
        *,
        token: str | None = None,
        identity: ServerIdentity | None = None,
        token_cfg: dict[str, Any] | None = None,
    ) -> None:
        self._socket_path = socket_path
        self._token = token
        self._identity = identity
        self._token_cfg = token_cfg
        self._running = False
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        """Start listening; refuse (typed) when another server answers."""
        self._running = True

        if sys.platform == "win32":
            # Windows: TCP localhost port; a bare str keeps port 8011.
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
                # No live server answered: stale wreckage, safe to rebind.
                socket_path.unlink()
            logger.info("Socket server starting on: %s", self._socket_path)
            try:
                self._server = await asyncio.start_unix_server(
                    self._handle_client, path=str(socket_path), limit=SOCKET_LINE_LIMIT
                )
            except OSError as exc:
                raise ConflictError(
                    f"Another Corpus-KB server is already listening on {socket_path}. "
                    "Stop it, or run this server on a different --port."
                ) from exc

        if self._token_cfg is not None:
            from corpus_kb.socket_identity import write_token

            try:
                write_token(self._token_cfg, token=self._token)
            except BaseException:
                await self.stop()
                raise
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
                    # Reader cap met: answer one typed frame, then close.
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
            # Unknown methods map to -32601, never to -32603.
            return _error(-32601, "Method not found", req_id)
        except CorpusError as exc:
            # Every taxonomy class answers its own socket code (issue #304).
            if exc.socket_code in _CALLER_INPUT_CODES:
                logger.warning("RPC method %s rejected: %s", method, exc)
            else:
                logger.error("RPC method %s failed: %s", method, exc)
            return _typed_error(exc, req_id)
        except Exception as exc:
            logger.error("RPC method %s failed: %s", method, exc)
            return _error(-32603, str(exc), req_id)

    def _token_ok(self, req: dict[str, Any]) -> bool:
        if self._token is None:
            return True
        presented = req.get("token")
        return isinstance(presented, str) and hmac.compare_digest(presented, self._token)

    async def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        from corpus_kb.api.socket_ops import dispatch

        return await dispatch(method, params)


# Singleton

_socket_server: JSONRPCServer | None = None


def get_socket_server(
    socket_path: str | int = DEFAULT_SOCKET_PATH,
    *,
    token: str | None = None,
    identity: ServerIdentity | None = None,
    token_cfg: dict[str, Any] | None = None,
) -> JSONRPCServer:
    global _socket_server
    if _socket_server is None:
        _socket_server = JSONRPCServer(
            socket_path, token=token, identity=identity, token_cfg=token_cfg
        )
    return _socket_server


def reset_socket_server() -> None:
    global _socket_server
    _socket_server = None
