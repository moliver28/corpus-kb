"""DuckDB FTS index lifecycle: one home for every table's fts index.

The DuckDB fts index never auto-updates: rows written after
``create_fts_index`` stay invisible to ``match_bm25`` (W0 spike 6,
findings/search-fts.md). ``ensure_table_fts_index`` enforces a COUNT
watermark: the table's row count must equal the index's ``docs`` row
count, else the index is dropped and rebuilt (drop is free; rebuild is
roughly 0.5 s per 5000 short chunks). The watermark catches inserts,
deletes, supersede waves, and a dropped index (a missing catalog entry
reads as stale). It cannot catch an in-place text change with a stable
count, so a write path that replaces text passes ``force=True``.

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

from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from corpus_kb.storage.sql_ident import check_identifier


def fts_schema(table: str) -> str:
    """The schema the fts extension builds for one table."""
    return "fts_main_" + check_identifier(table)


async def ensure_fts_index(gateway: Any) -> bool:
    """Rebuild the chunks fts index when it is missing or stale. True when rebuilt."""
    return await ensure_table_fts_index(
        gateway, "chunks", rebuild=lambda: rebuild_fts_index(gateway)
    )


_FTS_STATE_TABLE = "_corpus_fts_state"
_CREATE_FTS_STATE = (
    f"CREATE TABLE IF NOT EXISTS {_FTS_STATE_TABLE} "
    "(table_name VARCHAR PRIMARY KEY, signature VARCHAR NOT NULL)"
)
_READ_FTS_STATE = f"SELECT signature FROM {_FTS_STATE_TABLE} WHERE table_name = $1"
_WRITE_FTS_STATE = (
    f"INSERT INTO {_FTS_STATE_TABLE} (table_name, signature) VALUES ($1, $2) "
    "ON CONFLICT (table_name) DO UPDATE SET signature = excluded.signature"
)
_CLEAR_FTS_STATE = f"DELETE FROM {_FTS_STATE_TABLE} WHERE table_name = $1"


async def _fts_signature(gateway: Any, table: str, key_column: str) -> tuple[int, str]:
    """The table's row count and a content signature over (key, text)."""
    table_id = check_identifier(table)
    key_id = check_identifier(key_column)
    row = await gateway.fetchrow(
        f"SELECT count(*) AS total, coalesce(md5(string_agg("
        f"CAST({key_id} AS VARCHAR) || ':' || coalesce(text, ''), '|' ORDER BY {key_id})), '') "
        f"AS signature FROM {table_id}"
    )
    if row is None:
        return 0, ""
    return int(row["total"] or 0), str(row["signature"] or "")


async def ensure_table_fts_index(
    gateway: Any,
    table: str,
    rebuild: Callable[[], Awaitable[None]],
    *,
    force: bool = False,
    key_column: str = "chunk_id",
) -> bool:
    """Rebuild one table's fts index when it is missing or stale. True when rebuilt.

    Two watermarks: the table's row count against the index's ``docs``
    count, and a content signature (md5 over the ordered key:text pairs)
    stored in ``_corpus_fts_state``. The signature catches in-place text
    rewrites with a stable count (RB-04). A missing index raises
    ``CatalogException`` on that read, so a dropped index always rebuilds.
    Only a missing catalog entry takes the rebuild path silently; every
    other read error propagates (a locked file must fail loudly, not
    rebuild). ``force=True`` skips both checks: the index is static, so a
    same-count text replacement must still rebuild or the old terms survive.
    """
    import duckdb

    if not force:
        total, signature = await _fts_signature(gateway, table, key_column)
        try:
            indexed = await gateway.fetchval(f"SELECT count(*) FROM {fts_schema(table)}.docs")
        except duckdb.CatalogException:
            indexed = None
        if indexed is not None and int(indexed) == total:
            await gateway.execute(_CREATE_FTS_STATE)
            stored = await gateway.fetchval(_READ_FTS_STATE, table)
            if stored is not None and str(stored) == signature:
                return False
    await rebuild()
    _total, signature = await _fts_signature(gateway, table, key_column)
    await gateway.execute(_CREATE_FTS_STATE)
    await gateway.execute(_WRITE_FTS_STATE, table, signature)
    return True


async def mark_chunks_fts_dirty(gateway: Any) -> None:
    """Mark the chunks fts index stale so the next search rebuilds it.

    The COUNT watermark cannot see an in-place text or context rewrite.
    The chunk write paths call this after any rewrite; the content
    signature in ``ensure_table_fts_index`` then detects the change even
    if this best-effort marker cannot run.
    """
    with suppress(Exception):
        await gateway.execute(_CLEAR_FTS_STATE, "chunks")


async def rebuild_fts_index(gateway: Any) -> None:
    """Drop and recreate the fts index over chunks(chunk_id, text).

    FTS indexes have no ALTER on DuckDB (W0 spike 6): rebuild means
    DROP + CREATE. A missing index makes the DROP raise CatalogException;
    that state is the CREATE's own precondition, so it is suppressed.
    """
    import duckdb

    with suppress(Exception):  # autoload may have it already; the CREATE is the arbiter
        await gateway.execute("LOAD fts")
    with suppress(duckdb.CatalogException):
        await gateway.execute("PRAGMA drop_fts_index('main.chunks')")
    await gateway.execute("PRAGMA create_fts_index('main.chunks', 'chunk_id', 'text')")
