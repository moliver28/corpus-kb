"""The event-store bootstrap env, the tables probe, and the flag it feeds.

Eventsourcing creates its own tables when ``CREATE_TABLE`` is truthy, so a
static "y" re-runs DDL on every boot (F-10). The boot reads the flag once:
"n" only when every probed table exists, "y" otherwise. Any probe error
fails open — create-if-missing is harmless, a false "n" is not.

The env builders live here too: they are the same bootstrap concern (one
backend switch, one DSN), and keeping them beside the probe leaves
``application.py`` the app lifecycle only.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import re
from collections.abc import Coroutine
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from corpus_kb.errors import ConfigError

#: The probe SQL interpolates the derived table names, so they must stay
#: plain lower-case identifiers (review-w1 RVW-03 hardening).
_IDENTIFIER_PATTERN = re.compile(r"^[a-z_]+$")


def _postgres_env(conn_str: str) -> dict[str, str]:
    """Parse a Postgres connection string into env vars for eventsourcing.

    Args:
        conn_str: e.g. postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb

    Returns:
        Dict of eventsourcing env vars (POSTGRES_HOST, POSTGRES_PORT, etc.)
    """
    parsed = urlparse(conn_str)
    return {
        "PERSISTENCE_MODULE": "eventsourcing.postgres",
        "POSTGRES_DBNAME": parsed.path.lstrip("/"),
        "POSTGRES_HOST": parsed.hostname or "localhost",
        "POSTGRES_PORT": str(parsed.port or 5432),
        "POSTGRES_USER": parsed.username or "corpus_user",
        "POSTGRES_PASSWORD": parsed.password or "",
        "POSTGRES_SCHEMA": "public",
    }


def _sqlite_env(conn_str: str) -> dict[str, str]:
    """Build the env for the eventsourcing.sqlite module.

    SQLITE_DBNAME is the sidecar file BESIDE the .duckdb —
    ``storage.duckdb_support.events_sidecar_path`` owns the name, the
    same helper the migrate-data legs write to. One derivation: a
    verified migrate plus a backend flip reopens the SAME store, never
    the locked DuckDB file itself.
    """
    from corpus_kb.storage.duckdb_support import events_sidecar_path

    return {
        "PERSISTENCE_MODULE": "eventsourcing.sqlite",
        "SQLITE_DBNAME": events_sidecar_path(conn_str),
    }


def _eventsourcing_env(backend: str, conn_str: str) -> dict[str, str]:
    """Build the eventsourcing env for one backend ('postgres' | 'duckdb')."""
    if backend == "postgres":
        return _postgres_env(conn_str)
    if backend == "duckdb":
        return _sqlite_env(conn_str)
    raise ConfigError(f"Unknown event-store backend {backend!r}. Use 'postgres' or 'duckdb'.")


def events_table_names() -> tuple[str, str]:
    """The lib-owned table names, derived from the application class name.

    Raises ``ValueError`` when a derived name is not a plain identifier,
    so the probe f-string never carries an unsafe name.
    """
    from corpus_kb.domain.application import CorpusApplication

    prefix = str(CorpusApplication.name).lower()
    names = (f"{prefix}_events", f"{prefix}_snapshots")
    for name in names:
        if not _IDENTIFIER_PATTERN.match(name):
            raise ValueError(f"Unsafe events table name: {name}.")
    return names


async def events_tables_present(conn_str: str, backend: str) -> bool:
    """True only when every probed table exists; False only when one is missing.

    Any probe error RAISES. The caller owns the fail-open decision. The
    probe costs one connection with a 3-second timeout per call.
    """
    names = events_table_names()
    if backend == "duckdb" or conn_str.startswith("duckdb:///"):
        return _sidecar_tables_present(conn_str, names)
    import asyncpg  # the DuckDB route must import this module without it

    conn = await asyncpg.connect(conn_str, timeout=3)
    try:
        row = await conn.fetchrow(
            f"SELECT to_regclass('public.{names[0]}') AS events,"
            f"to_regclass('public.{names[1]}') AS snapshots"
        )
    finally:
        await conn.close()
    return bool(row) and bool(row["events"]) and bool(row["snapshots"])


def _sidecar_tables_present(conn_str: str, names: tuple[str, str]) -> bool:
    """Check the SQLite sidecar for both tables; missing file means fresh."""
    import sqlite3

    from corpus_kb.storage.duckdb_support import events_sidecar_path

    path = Path(events_sidecar_path(conn_str))
    if not path.exists():
        return False
    con = sqlite3.connect(path)
    try:
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN (?, ?)", names
        ).fetchall()
    finally:
        con.close()
    return set(names).issubset({str(row[0]) for row in rows})


def _run_probe(coro: Coroutine[Any, Any, bool]) -> bool:
    """Run one async probe with or without a running loop in this thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def events_create_table_flag(conn_str: str, backend: str) -> str:
    """\"y\" unless every event table is proven present; probe errors fail open.

    Called once per app construction; ``get_app`` caches the app, so the
    3-second probe cost lands once per process per DSN.
    """
    try:
        present = _run_probe(events_tables_present(conn_str, backend))
    except Exception:
        return "y"
    return "n" if present else "y"
