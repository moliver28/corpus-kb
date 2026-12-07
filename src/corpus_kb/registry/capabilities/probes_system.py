"""The system and storage probes: docker, Postgres, DuckDB, executables.

Read-only answers with bounded waits (the design's probe contract).
The model-side probes live in ``probes``; these cover the machine the
runtime runs on.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from typing import cast

from corpus_kb.registry.capabilities.base import MISSING, PRESENT, ProbeContext
from corpus_kb.registry.capabilities.probes import (
    EXEC_PROBE_TIMEOUT_S,
    POSTGRES_IMAGE,
)


async def probe_duckdb_file(ctx: ProbeContext) -> str:
    """The DuckDB store row: the configured file holds the schema.

    Presence means the file exists AND one read-only query finds its
    ``schema_migrations`` marker table. A crashed half ``setup`` run
    leaves a schema-less file; it classifies as missing, never as
    reused, so the row's hint sends the user back to setup.
    """
    database = ctx.config.get("database")
    dsn = str(database.get("connection_string") or "") if isinstance(database, dict) else ""
    if not dsn:
        return MISSING
    from corpus_kb.storage.duckdb_support import duckdb_conn_string_to_path

    try:
        path = duckdb_conn_string_to_path(dsn)
    except Exception:
        return MISSING
    file = Path(path)
    if not file.exists():
        return MISSING
    try:
        import duckdb

        con = duckdb.connect(str(file), read_only=True)
        try:
            rows = con.execute(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_name = 'schema_migrations' LIMIT 1"
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return MISSING
    return PRESENT if rows else MISSING


async def probe_duckdb_extension(ctx: ProbeContext, name: str) -> str:
    """One DuckDB extension row: ``duckdb_extensions()`` says installed.

    The query is read-only: it never runs INSTALL and never downloads
    (the audit's U4 hazard stays on the provision side).
    """
    try:
        import duckdb
    except ImportError:
        return MISSING
    try:
        con = duckdb.connect(":memory:")
        try:
            rows = con.execute(
                "SELECT installed FROM duckdb_extensions() WHERE extension_name = ?",
                [name],
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return MISSING
    return PRESENT if bool(rows and rows[0][0]) else MISSING


async def probe_postgres_server(ctx: ProbeContext) -> str:
    """The Postgres server row: the configured DSN answers (3s cap)."""
    if not ctx.conn_str:
        return MISSING
    from corpus_kb._setup.setup_steps import check_postgres

    ok, _message = await check_postgres(ctx.conn_str)
    return PRESENT if ok else MISSING


async def probe_postgres_image(ctx: ProbeContext) -> str:
    """The Postgres image row: the pinned image exists in docker."""
    if shutil.which("docker") is None:
        return MISSING
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            ["docker", "image", "inspect", POSTGRES_IMAGE],
            capture_output=True,
            timeout=EXEC_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return MISSING
    return PRESENT if proc.returncode == 0 else MISSING


async def probe_docker_compose(ctx: ProbeContext) -> str:
    """The Docker + compose row: the CLI answers ``compose version``."""
    if shutil.which("docker") is None:
        return MISSING
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            ["docker", "compose", "version"],
            capture_output=True,
            timeout=EXEC_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return MISSING
    return PRESENT if proc.returncode == 0 else MISSING


async def probe_binary(ctx: ProbeContext, name: str) -> str:
    """One executable row (cosign, llama-server): on PATH."""
    return PRESENT if shutil.which(name) is not None else MISSING


async def probe_live_server(ctx: ProbeContext) -> str:
    """The live corpus-kb server row: the socket endpoint answers."""
    from corpus_kb.socket_target import _probe_live, resolve_socket_target

    try:
        target = resolve_socket_target(cast("dict[str, object]", ctx.config))
        live = await asyncio.wait_for(_probe_live(target), timeout=2.0)
    except Exception:
        return MISSING
    return PRESENT if live else MISSING


async def probe_browser_tab(ctx: ProbeContext) -> str:
    """The browser tab row (E8): never present at rest; trigger is start.

    A tab is an action of ``corpus-kb start``, not a resident artifact.
    The probe answers missing and the provision notes the env switch.
    """
    return MISSING


async def probe_launchd_daemon(ctx: ProbeContext) -> str:
    """The launchd daemon row (H12): the plist exists."""
    plist = Path.home() / "Library" / "LaunchAgents" / "com.corpuskb.server.plist"
    return PRESENT if plist.exists() else MISSING


async def probe_plugin_engine(ctx: ProbeContext) -> str:
    """The plugin engine row (M7): the installed engine tree exists.

    The path is the plugin's own resolution chain (``engine_paths``:
    ``CORPUS_KB_STATE_DIR`` or ``~/.corpus-kb``, then ``engine``).
    """
    env = os.environ.get("CORPUS_KB_STATE_DIR", "")
    root = Path(env) if env else Path.home() / ".corpus-kb"
    return PRESENT if (root / "engine").exists() else MISSING


__all__ = [
    "POSTGRES_IMAGE",
    "probe_binary",
    "probe_browser_tab",
    "probe_docker_compose",
    "probe_duckdb_extension",
    "probe_duckdb_file",
    "probe_launchd_daemon",
    "probe_live_server",
    "probe_plugin_engine",
    "probe_postgres_image",
    "probe_postgres_server",
]
