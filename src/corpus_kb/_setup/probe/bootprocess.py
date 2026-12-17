"""Spawn the engine for the probe's degraded boot rows (Wave 0c).

One boot attempt: resolve the console script, migrate a scratch DuckDB
store, start the engine degraded (dead embedder host, no UI), and poll
the status route until it serves. Split out of ``bootrows.py`` so the
row assembly and the process mechanics stay under the 250-line ceiling.

The store is migrated BEFORE the timer starts (bench P1 precedent): the
row measures boot, not migration. The embedder host is a constant dead
loopback port, so the engine boots and serves lexical-only.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from subprocess import Popen

#: The engine boots degraded when the embedder host refuses every
#: connect. Port 1 is the constant dead port (the osrows refusal port).
DEAD_EMBEDDER_HOST = "http://127.0.0.1:1"

#: How long one boot may take before the attempt is judged failed.
READY_DEADLINE_S = 60.0

#: Poll cadence for the ready check.
_POLL_INTERVAL_S = 0.02


def console_script() -> str | None:
    """The console script beside this interpreter, else the PATH one.

    The probe measures the install it runs in: a venv's ``Scripts``
    directory carries the matching ``corpus-kb`` launcher, and an entry
    on PATH may belong to a different checkout entirely.
    """
    local = Path(sys.executable).parent / ("corpus-kb.exe" if os.name == "nt" else "corpus-kb")
    if local.is_file():
        return str(local)
    return shutil.which("corpus-kb")


def one_boot(exe: str, tmp: Path, port: int) -> tuple[float | None, Popen[Any] | None]:
    """Spawn the engine degraded on a scratch store; time to first serve.

    Returns ``(ready_ms, process)``; ``ready_ms`` is None (with the
    process still returned for cleanup) when the deadline passes.
    """
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

    dsn = duckdb_path_to_conn_string(tmp / "boot.duckdb")
    run_duckdb_migrations(dsn)
    env = os.environ | {
        "CORPUS_KB_DATABASE_URL": dsn,
        "CORPUS_KB_DATABASE_BACKEND": "duckdb",
        "CORPUS_KB_GRAPH_BACKEND": "duckdb",
        "CORPUS_KB_HOST": "127.0.0.1",
        "CORPUS_KB_UI_OPEN": "0",
        "CORPUS_KB_OLLAMA_HOST": DEAD_EMBEDDER_HOST,
    }
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(
            [exe, "start", "--transport", "http", "--port", str(port)],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        started = time.perf_counter()
        try:
            return poll_ready(port, started), proc
        except TimeoutError:
            log.seek(0)
            tail = log.read()[-500:]
            print(f"[probe] boot timeout on port {port}. Log tail: {tail}", file=sys.stderr)
            return None, proc


def poll_ready(port: int, started: float) -> float:
    """Milliseconds until GET /api/ingest/status answers 200.

    Raises ``TimeoutError`` when the deadline passes; the caller turns
    that into the honest skip.
    """
    import httpx

    url = f"http://127.0.0.1:{port}/api/ingest/status"
    with httpx.Client(timeout=2.0) as client:
        while time.perf_counter() - started < READY_DEADLINE_S:
            try:
                if client.get(url).status_code == 200:
                    return (time.perf_counter() - started) * 1000.0
            except (httpx.TransportError, ValueError):
                pass
            time.sleep(_POLL_INTERVAL_S)
    raise TimeoutError(f"Port {port} never met the {READY_DEADLINE_S:g} s boot deadline.")


def terminate_tree(proc: Popen[Any] | None) -> None:
    """Kill the boot process and its children (the script shim spawns one)."""
    if proc is None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)


def pick_base_port(count: int) -> int:
    """The first base port whose whole run of ``count`` ports refuse."""
    base = 8970
    for _ in range(20):
        busy = False
        for port in range(base, base + count):
            with socket.socket() as sock:
                sock.settimeout(0.2)
                busy = busy or sock.connect_ex(("127.0.0.1", port)) == 0
        if not busy:
            return base
        base += count + 10
    raise RuntimeError("No free port range for the boot rows.")
