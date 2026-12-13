#!/usr/bin/env python3
"""SPA e2e orchestrator (UI SPA program Task 9, gate `poe ui-e2e`).

Boots a REAL corpus-kb server on a throwaway database, preloads the
demo corpus, runs the Playwright smoke + axe scan, then tears both
down. Requires: a reachable Postgres (tests/research_db.py recipe),
the venv console script (corpus-kb), pnpm, and the Playwright chromium
browser (`pnpm -C ui_src exec playwright install chromium` once).

The ask LLM endpoint points at a closed port. The smoke then sees the
honest degraded badge at once, with no model-timer race.

Exit code: the Playwright run's exit code (0 = smoke green).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))

os.environ.setdefault("CORPUS_KB_TEST_DB", "corpus_kb_e2e")

import research_db  # noqa: E402  (tests/ helper; shared bootstrap)

PORT = 8010
BASE = f"http://localhost:{PORT}"


def wait_for_app(timeout_s: int = 90) -> None:
    """Poll /app/ until the SPA mount answers."""
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    with httpx.Client(timeout=5) as client:
        while time.monotonic() < deadline:
            try:
                response = client.get(f"{BASE}/app/")
                response.raise_for_status()
                if response.status_code == 200:
                    return
            except (httpx.HTTPError, OSError) as exc:  # connection refused, etc.
                last_error = exc
            time.sleep(1.0)
    raise RuntimeError(f"the server never answered on {BASE}/app/: {last_error}")


def preload_demo() -> None:
    """POST /api/demo/load (idempotent; embeds the five sample files)."""
    with httpx.Client(timeout=600) as client:
        response = client.post(
            f"{BASE}/api/demo/load",
            content=b"{}",
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
    body = response.content.decode("utf-8", errors="replace")
    print(f"demo preload: HTTP {response.status_code} {body[:120]}")


def write_llm_override() -> Path:
    """Point llm.base_url at a closed port for a fast, honest degrade."""
    config = yaml.safe_load((REPO / "config.yaml").read_text(encoding="utf-8")) or {}
    llm = config.setdefault("llm", {})
    llm["base_url"] = "http://127.0.0.1:9"
    # This recipe boots a Postgres service, so the override pins the
    # backend explicitly: since the W1-c flip the shipped default is
    # duckdb, and a duckdb backend with a Postgres DSN fails at boot.
    database = config.setdefault("database", {})
    database["backend"] = "postgres"
    # The graph engine needs the same pin: the shipped default is
    # duckdb too, and the Postgres boot refuses it (this stack runs AGE).
    graph = config.setdefault("graph", {})
    graph["backend"] = "age"
    # Windows derives the JSON-RPC socket port as HTTP + 1000 (9010 for
    # the e2e port 8010); a desktop app that happens to hold 9010 would
    # abort the boot (api/socket.py _probe_live). The pin rides the
    # existing server.socket_port leaf; POSIX names a socket file and
    # ignores this key, so CI legs are unaffected.
    server = config.setdefault("server", {})
    server["socket_port"] = 9014
    # The ask path re-loads config per request. Playwright cleans its
    # test-results dir at run start, so the override must live outside it.
    path = Path(tempfile.gettempdir()) / f"corpus-kb-e2e-config-{os.getpid()}.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def run_playwright() -> int:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise RuntimeError("pnpm not found on PATH (the poe ui-* targets export it)")
    return subprocess.call([pnpm, "-C", "ui_src", "exec", "playwright", "test"], cwd=str(REPO))


def main() -> int:
    dsn = asyncio.run(research_db.create_research_db())
    print(f"throwaway database ready: {dsn}")
    server = None
    log_handle = None
    try:
        # The venv console script wins: a global corpus-kb shim (e.g. an
        # Anaconda Scripts entry) cannot import the project package.
        exe = str(Path(sys.executable).parent / "corpus-kb.exe")
        if not Path(exe).is_file():
            exe = shutil.which("corpus-kb") or exe
        # CORPUS_KB_CONFIG replaces the root config file, so the override is
        # the full root config with llm.base_url re-pointed. The ask path
        # refuses fast and the degraded badge renders at once (#218, #226).
        env = {
            **os.environ,
            "CORPUS_KB_DATABASE_URL": dsn,
            "CORPUS_KB_CONFIG": str(write_llm_override()),
        }
        # A just-killed server can leave port 8010 unbindable for a few
        # seconds on Windows; retry the start instead of failing the run.
        server_log = REPO / "ui_src" / "test-results" / "server.log"
        server_log.parent.mkdir(parents=True, exist_ok=True)
        # Open once in append mode: failed attempts keep their output for
        # the artifact upload instead of truncating each retry.
        log_handle = server_log.open("a")
        for attempt in range(1, 4):
            log_handle.write(f"--- ui_e2e server start (attempt {attempt}) ---\n")
            log_handle.flush()
            server = subprocess.Popen(
                [exe, "start", "--transport", "http", "--port", str(PORT)],
                env=env,
                cwd=str(REPO),
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
            try:
                wait_for_app()
                break
            except RuntimeError:
                if attempt == 3:
                    server.terminate()
                    log_handle.close()
                    raise
                server.terminate()
                server.wait(timeout=15)
                time.sleep(2)
        preload_demo()
        return run_playwright()
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
        if log_handle is not None and not log_handle.closed:
            log_handle.close()
        research_db.set_env(dsn)
        try:
            asyncio.run(research_db.drop_research_db())
        finally:
            research_db.unset_env()
        print("teardown complete")


if __name__ == "__main__":
    sys.exit(main())
