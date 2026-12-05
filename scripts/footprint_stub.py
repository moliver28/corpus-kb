#!/usr/bin/env python3
"""The PRESENT leg's Ollama stand-ins: a stub server and a fake binary.

The stub answers the two endpoints the shipped code probes: ``GET
/api/tags`` (server + model presence) and ``POST /api/embed``
(deterministic constant vectors, width from the request's
``dimensions`` field or the leg's configured width). Every other path
answers ``{}`` with a logged line, so an unexpected probe shows up in
the leg artifact instead of crashing the leg.

The fake ``ollama`` executable sits on the leg's PATH. It appends its
arguments to a log file and exits 1: it is the pull counter, because
model pulls go through the binary (design F0, PRESENT leg).
"""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_EMBED_DIMS = 2560


class StubRecorder:
    """Append-only JSONL log of the paths the stub was asked for."""

    def __init__(self, log_path: str) -> None:
        self._handle = open(log_path, "a", encoding="utf-8")

    def record(self, method: str, path: str) -> None:
        self._handle.write(json.dumps({"method": method, "path": path}) + "\n")
        self._handle.flush()


class OllamaStubHandler(BaseHTTPRequestHandler):
    """/api/tags, /api/embed, and a logged {} for every other path."""

    log: StubRecorder
    model: str
    dims: int

    def log_message(self, fmt: str, *args: object) -> None:  # silence stderr
        return

    def _answer(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _vector(self, request: dict[str, object]) -> list[float]:
        dims = request.get("dimensions")
        width = int(dims) if isinstance(dims, int) and dims > 0 else self.dims
        return [0.125] * width

    def do_GET(self) -> None:  # noqa: N802 (http.server contract)
        self.log.record("GET", self.path)
        if self.path.split("?")[0] == "/api/tags":
            self._answer({"models": [{"name": self.model, "model": self.model}]})
            return
        self._answer({})

    def do_POST(self) -> None:  # noqa: N802 (http.server contract)
        self.log.record("POST", self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            request: dict[str, object] = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            request = {}
        if not isinstance(request, dict):
            request = {}
        if self.path.split("?")[0] == "/api/embed":
            inputs = request.get("input")
            count = len(inputs) if isinstance(inputs, list) and inputs else 1
            vector = self._vector(request)
            self._answer(
                {
                    "model": str(request.get("model") or self.model),
                    "embeddings": [list(vector) for _ in range(count)],
                    "prompt_eval_count": 1,
                }
            )
            return
        self._answer({})


class OllamaStub:
    """One bound loopback listener; serve() blocks until shutdown()."""

    def __init__(self, log_path: str, model: str, dims: int) -> None:
        self.recorder = StubRecorder(log_path)
        handler = type(
            "BoundOllamaStubHandler",
            (OllamaStubHandler,),
            {"log": self.recorder, "model": model, "dims": dims},
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])

    def serve(self) -> None:
        self.server.serve_forever(poll_interval=0.2)

    def shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.recorder._handle.close()


def write_fake_ollama(bin_dir: str, log_path: str) -> str:
    """The fake ``ollama`` executable: log argv, exit 1. Returns its path."""
    log = log_path.replace("\\", "/")
    if sys.platform == "win32":
        path = os.path.join(bin_dir, "ollama.cmd")
        body = f'@echo off\necho %* >> "{log}"\nexit /b 1\n'
    else:
        path = os.path.join(bin_dir, "ollama")
        body = f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> "{log}"\nexit 1\n'
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(body)
    if sys.platform != "win32":
        os.chmod(path, 0o755)
    return path


__all__ = ["OllamaStub", "write_fake_ollama"]
