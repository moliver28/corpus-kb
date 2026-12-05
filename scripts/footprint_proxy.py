#!/usr/bin/env python3
"""Recording proxy for the footprint probe (design F0, BARE/PRESENT legs).

One stdlib-only HTTP proxy the leg's processes reach through the
HTTP(S)_PROXY environment variables. It records every outbound host it
sees to a JSONL log, relays the stage's allowlisted hosts for real, and
answers 502 for everything else, so a hidden download fails loud instead
of passing green. Clients that ignore the proxy variables egress
directly; the leg's psutil connection audit catches those as bypasses
(see scripts/footprint_lib.py).

Host names are matched exactly (no suffix rules): an allowlisted
``pypi.org`` never covers ``evil-pypi.org.example.com``.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

RELAY_TIMEOUT_S = 120.0
_TUNNEL_CHUNK = 65536


class Recorder:
    """Thread-safe allowlist + JSONL host log shared by the handlers."""

    def __init__(self, allow: set[str], log_path: str) -> None:
        self._lock = threading.Lock()
        self._allow = set(allow)
        self._log = open(log_path, "a", encoding="utf-8")
        self.seen: dict[str, int] = {}

    def allowlist(self) -> set[str]:
        with self._lock:
            return set(self._allow)

    def add_allowed(self, host: str) -> None:
        with self._lock:
            self._allow.add(host)

    def record(self, host: str, port: int, path: str, allowed: bool) -> None:
        with self._lock:
            self.seen[host] = self.seen.get(host, 0) + 1
            self._log.write(
                json.dumps({"host": host, "port": port, "path": path, "allowed": allowed})
                + "\n"
            )
            self._log.flush()

    def close(self) -> None:
        with self._lock:
            self._log.close()


def _host_of(authority: str) -> tuple[str, int]:
    parts = urlsplit(f"proxy://{authority}")
    return parts.hostname or "", parts.port or 443


class RecordingHandler(BaseHTTPRequestHandler):
    """CONNECT tunnel + absolute-URI forwarder with a 502 for strangers."""

    recorder: Recorder

    def log_message(self, fmt: str, *args: object) -> None:  # silence stderr
        return

    def _allowed(self, host: str) -> bool:
        return host in self.recorder.allowlist()

    def _deny(self, host: str, port: int) -> None:
        self.recorder.record(host, port, self.path, allowed=False)
        body = b"footprint proxy: host not allowlisted for this stage"
        self.send_response(502)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _relay(self, source: socket.socket, first: bytes, upstream: socket.socket) -> None:
        upstream.sendall(first)
        sockets = [source, upstream]
        try:
            while sockets:
                ready = _select_readable(sockets, RELAY_TIMEOUT_S)
                if not ready:
                    break
                for sock in ready:
                    chunk = sock.recv(_TUNNEL_CHUNK)
                    if not chunk:
                        sockets.remove(sock)
                        continue
                    other = upstream if sock is source else source
                    other.sendall(chunk)
        except OSError:
            pass
        finally:
            for sock in sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def do_CONNECT(self) -> None:  # noqa: N802 (http.server contract)
        host, port = _host_of(self.path)
        if not self._allowed(host):
            self._deny(host, port)
            return
        self.recorder.record(host, port, self.path, allowed=True)
        try:
            upstream = socket.create_connection((host, port), timeout=RELAY_TIMEOUT_S)
        except OSError:
            self.send_error(502, f"footprint proxy: cannot reach {host}")
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        source = self.connection
        self.connection.settimeout(RELAY_TIMEOUT_S)
        try:
            first = source.recv(_TUNNEL_CHUNK)
            if first:
                self._relay(source, first, upstream)
        finally:
            upstream.close()

    def _forward(self, body: bytes) -> None:
        parts = urlsplit(self.path)
        host, port = parts.hostname or "", parts.port or 80
        if not self._allowed(host):
            self._deny(host, port)
            return
        self.recorder.record(host, port, parts.path or "/", allowed=True)
        try:
            upstream = socket.create_connection((host, port), timeout=RELAY_TIMEOUT_S)
        except OSError:
            self.send_error(502, f"footprint proxy: cannot reach {host}")
            return
        with upstream:
            upstream.sendall(_rebuild_request(self, parts, body))
            upstream.settimeout(RELAY_TIMEOUT_S)
            chunks = b""
            try:
                while True:
                    chunk = upstream.recv(_TUNNEL_CHUNK)
                    if not chunk:
                        break
                    chunks += chunk
                    self.wfile.write(chunk)
            except OSError:
                pass
            if not chunks:
                self.send_error(502, "footprint proxy: empty answer upstream")

    def do_GET(self) -> None:  # noqa: N802 (http.server contract)
        self._forward(b"")

    def do_POST(self) -> None:  # noqa: N802 (http.server contract)
        length = int(self.headers.get("Content-Length") or 0)
        self._forward(self.rfile.read(length) if length else b"")


def _select_readable(sockets: list[socket.socket], timeout: float) -> list[socket.socket]:
    import select

    return list(select.select(sockets, [], [], timeout)[0])


def _rebuild_request(handler: RecordingHandler, parts: object, body: bytes) -> bytes:
    """The origin-form request line the upstream host expects."""
    head = handler.request_version.replace("HTTP/1.0", "HTTP/1.1")
    lines = [f"{handler.command} {getattr(parts, 'path', '/')} {head}"]
    for key, value in handler.headers.items():
        if key.lower() in ("proxy-connection", "proxy-authorization"):
            continue
        lines.append(f"{key}: {value}")
    lines.append("Connection: close")
    head_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
    return head_bytes + body if body else head_bytes


class RecordingProxy:
    """One bound listener; serve() blocks until shutdown()."""

    def __init__(self, allow: set[str], log_path: str) -> None:
        self.recorder = Recorder(allow, log_path)
        handler = type("BoundRecordingHandler", (RecordingHandler,), {"recorder": self.recorder})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])

    def serve(self) -> None:
        self.server.serve_forever(poll_interval=0.2)

    def shutdown(self) -> dict[str, int]:
        self.server.shutdown()
        self.server.server_close()
        seen = self.recorder.seen
        self.recorder.close()
        return seen


def spawn_proxy(allow: set[str], log_path: str) -> tuple[RecordingProxy, threading.Thread]:
    """Start the proxy on a daemon thread; (proxy, thread)."""
    proxy = RecordingProxy(allow, log_path)
    thread = threading.Thread(target=proxy.serve, name="footprint-proxy", daemon=True)
    thread.start()
    return proxy, thread


__all__ = ["Recorder", "RecordingProxy", "spawn_proxy"]
