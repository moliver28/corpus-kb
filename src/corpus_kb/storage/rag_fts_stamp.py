"""The FTS-index stamp: skip the rebuild while the table is unchanged.

Design F5(g), measured first (moving-parts program, D2 PR-B): on DuckDB
1.5.6 ``PRAGMA create_fts_index`` PERSISTS in the database file — after a
close and a reopen the ``fts_main_<table>`` schema and its ``match_bm25``
macro answer without recreating (probe: 10k rows 41 ms, 100k rows 110 ms
first query; rebuild 0.14 s at 10k, 1.13 s at 100k). The index is also
static, so a table that has not changed needs no rebuild.

The stamp is one runtime table (``rag_fts_stamp``) mapping the rag table
name to the row count at the last rebuild. Every write path
(``ingest``, and ``initialize`` after a count change) rebuilds and
restamps; a start whose count matches the stamp skips the rebuild. The
table is backend-private, the store is single-writer, and nothing
writes it between processes, so a count match means unchanged.

``LOAD fts`` still runs on both paths: the extension is per-connection
and the lexical arm needs it (a no-op when already loaded).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from corpus_kb.storage.gateway import SqlGateway

logger = logging.getLogger(__name__)

_STAMP_TABLE = "rag_fts_stamp"


async def ensure_fts_index(
    gateway: SqlGateway,
    table: str,
    rebuild: Callable[[], Awaitable[None]],
    force: bool = False,
) -> None:
    """Rebuild the FTS index when the stamp says the table changed.

    The ``rebuild`` callable is the backend's own ``_rebuild_fts`` (LOAD
    plus ``PRAGMA create_fts_index(..., overwrite=1)``). ``force=True``
    skips the stamp check. The ingest path passes it: a replacement with
    the same chunk count must still rebuild, or the static index keeps
    the old text's terms.
    """
    await gateway.execute("LOAD fts")
    await gateway.execute(
        f"CREATE TABLE IF NOT EXISTS {_STAMP_TABLE}"
        " (table_name VARCHAR PRIMARY KEY, row_count BIGINT NOT NULL,"
        " rebuilt_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )
    if not force and await _stamp_matches(gateway, table):
        logger.info("FTS index for %s is current; rebuild skipped.", table)
        return
    await rebuild()
    await _write_stamp(gateway, table)


async def _stamp_matches(gateway: SqlGateway, table: str) -> bool:
    """True when the recorded count equals the live row count."""
    stamped = await gateway.fetchval(
        f"SELECT row_count FROM {_STAMP_TABLE} WHERE table_name = ?", table
    )
    if stamped is None:
        return False
    live = await gateway.fetchval(f"SELECT count(*) FROM {table}")
    return live == stamped


async def _write_stamp(gateway: SqlGateway, table: str) -> None:
    """Record the rebuilt row count (the stamp table already exists)."""
    live = await gateway.fetchval(f"SELECT count(*) FROM {table}")
    await gateway.execute(
        f"INSERT INTO {_STAMP_TABLE} (table_name, row_count) VALUES (?, ?)"
        " ON CONFLICT (table_name) DO UPDATE SET row_count = excluded.row_count,"
        " rebuilt_at = now()",
        table,
        live,
    )
