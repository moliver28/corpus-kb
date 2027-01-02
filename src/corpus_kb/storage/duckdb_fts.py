"""DuckDB FTS index lifecycle: one home for every table's fts index.

The DuckDB fts index never auto-updates: rows written after
``create_fts_index`` stay invisible to ``match_bm25`` (W0 spike 6,
findings/search-fts.md). ``ensure_table_fts_index`` enforces a COUNT
watermark and a content signature: the table's row count must equal the
index's ``docs`` row count and, when a signature is supplied, the stored
signature must match the current indexed content. Else the index is rebuilt
(drop is free; rebuild is roughly 0.5 s per 5000 short chunks). The
watermark catches inserts, deletes, supersede waves, and a dropped index (a
missing catalog entry reads as stale). The signature catches in-place text or
``context_blurb`` rewrites with a stable count. A write path that replaces
text can also pass ``force=True``.

The check-and-rebuild sequence runs under one per-table async lock, so
concurrent callers converge on one valid index instead of racing DROP +
CREATE. The CREATE is idempotent (``overwrite=1``).

DuckDB 1.4 decisions recorded here:

- ``match_bm25`` is a scalar macro in schema ``fts_main_<table>``; the index
  tables persist in the file, so queries work after reopen without a LOAD.
- CONJUNCTIVE MODE STAYS OFF. duckdb-fts issue #15 is present in 1.4.5: a
  conjunctive query that contains a stopword always returns zero rows,
  because the macro counts unfiltered tokens against stopword-filtered
  index entries. The lexical arm sanitizes and stays disjunctive.
- ``LOAD fts`` is attempted best-effort before the first create; a missing
  extension surfaces from the CREATE itself, never from the LOAD.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from corpus_kb.storage.sql_ident import check_identifier

#: Columns indexed for the chunks FTS index. Mirrors the Postgres lexical
#: expression ``coalesce(chunks.context_blurb,'') || ' ' || chunks.text``
#: (handlers/query_vector_rows.py::fts_vector_expression).
FTS_CHUNK_COLUMNS: tuple[str, ...] = ("text", "context_blurb")

_TABLE_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def fts_schema(table: str) -> str:
    """The schema the fts extension builds for one table."""
    return "fts_main_" + check_identifier(table)


def _table_lock(table: str) -> asyncio.Lock:
    """One lock per (running event loop, table) for check-and-rebuild."""
    key = (id(asyncio.get_running_loop()), table)
    lock = _TABLE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _TABLE_LOCKS[key] = lock
    return lock


def _signature_key(table: str) -> str:
    return f"fts_signature:{table}"


async def _chunks_signature(gateway: Any) -> str:
    """A stable fingerprint of the indexed chunks columns (order-free)."""
    row = await gateway.fetchrow(
        "SELECT count(*) AS total, coalesce(sum(hash("
        "coalesce(text, '') || chr(0) || coalesce(context_blurb, '')"
        ")), 0) AS digest FROM chunks"
    )
    if row is None:
        return "0:0"
    return f"{int(row['total'])}:{row['digest']}"


async def _read_signature(gateway: Any, table: str) -> str | None:
    value = await gateway.fetchval("SELECT value FROM meta WHERE key = ?", _signature_key(table))
    return str(value) if value is not None else None


async def _write_signature(gateway: Any, table: str, signature: str) -> None:
    await gateway.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        _signature_key(table),
        signature,
    )


async def ensure_fts_index(gateway: Any) -> bool:
    """Rebuild the chunks fts index when it is missing or stale. True when rebuilt."""
    return await ensure_table_fts_index(
        gateway,
        "chunks",
        rebuild=lambda: rebuild_fts_index(gateway),
        signature=lambda: _chunks_signature(gateway),
    )


async def ensure_table_fts_index(
    gateway: Any,
    table: str,
    rebuild: Callable[[], Awaitable[None]],
    *,
    force: bool = False,
    signature: Callable[[], Awaitable[str]] | None = None,
) -> bool:
    """Rebuild one table's fts index when it is missing or stale. True when rebuilt.

    The watermark is the table's row count against the index's ``docs``
    count. A missing index raises ``CatalogException`` on that read, so a
    dropped index always rebuilds. Only a missing catalog entry takes the
    rebuild path silently; every other read error propagates (a locked
    file must fail loudly, not rebuild). When ``signature`` is given, a
    matching count also requires the stored content signature to match, so
    an in-place text/context_blurb rewrite with the same row count rebuilds.
    ``force=True`` skips both checks. The whole check-and-rebuild runs under
    one per-table lock.
    """
    import duckdb

    async with _table_lock(table):
        if not force:
            total = await gateway.fetchval(f"SELECT count(*) FROM {check_identifier(table)}")
            try:
                indexed = await gateway.fetchval(f"SELECT count(*) FROM {fts_schema(table)}.docs")
            except duckdb.CatalogException:
                indexed = None
            if indexed is not None and int(indexed) == int(total or 0):
                if signature is None:
                    return False
                current = await signature()
                try:
                    stored = await _read_signature(gateway, table)
                except duckdb.CatalogException:
                    stored = None
                if stored == current:
                    return False
        await rebuild()
        if signature is not None:
            current = await signature()
            with suppress(duckdb.CatalogException):
                await _write_signature(gateway, table, current)
        return True


async def rebuild_fts_index(gateway: Any) -> None:
    """Create or replace the fts index over chunks(chunk_id, text, context_blurb).

    FTS indexes have no ALTER on DuckDB (W0 spike 6): rebuild means DROP +
    CREATE. A missing index makes the DROP raise CatalogException; that state
    is the CREATE's own precondition, so it is suppressed. ``overwrite=1``
    makes the CREATE idempotent if another caller created it first.
    """
    import duckdb

    with suppress(Exception):  # autoload may have it already; the CREATE is the arbiter
        await gateway.execute("LOAD fts")
    with suppress(duckdb.CatalogException):
        await gateway.execute("PRAGMA drop_fts_index('main.chunks')")
    try:
        await gateway.execute(
            "PRAGMA create_fts_index('main.chunks', 'chunk_id', 'text',"
            " 'context_blurb', overwrite=1)"
        )
    except duckdb.CatalogException as exc:
        if "already exists" not in str(exc):
            raise
    with suppress(duckdb.CatalogException):
        await _write_signature(gateway, "chunks", await _chunks_signature(gateway))
