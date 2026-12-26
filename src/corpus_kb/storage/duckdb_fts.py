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


async def ensure_table_fts_index(
    gateway: Any,
    table: str,
    rebuild: Callable[[], Awaitable[None]],
    *,
    force: bool = False,
) -> bool:
    """Rebuild one table's fts index when it is missing or stale. True when rebuilt.

    The watermark is the table's row count against the index's ``docs``
    count. A missing index raises ``CatalogException`` on that read, so a
    dropped index always rebuilds. Only a missing catalog entry takes the
    rebuild path silently; every other read error propagates (a locked
    file must fail loudly, not rebuild). ``force=True`` skips the
    watermark: the index is static, so a same-count text replacement must
    still rebuild or the old terms survive.
    """
    import duckdb

    if not force:
        total = await gateway.fetchval(f"SELECT count(*) FROM {check_identifier(table)}")
        try:
            indexed = await gateway.fetchval(f"SELECT count(*) FROM {fts_schema(table)}.docs")
        except duckdb.CatalogException:
            indexed = None
        if indexed is not None and int(indexed) == int(total or 0):
            return False
    await rebuild()
    return True


async def _verify_chunks_fts_index(gateway: Any) -> None:
    """Prove the surviving chunks index matches chunks and answers match_bm25."""
    total = await gateway.fetchval("SELECT count(*) FROM chunks")
    indexed = await gateway.fetchval(f"SELECT count(*) FROM {fts_schema('chunks')}.docs")
    if int(indexed or 0) != int(total or 0):
        raise RuntimeError(f"FTS index on chunks has {indexed} docs for {int(total or 0)} chunks.")
    schema = fts_schema("chunks")
    await gateway.fetchval(
        f"SELECT count(*) FROM (SELECT chunks.chunk_id,"
        f" {schema}.match_bm25(chunks.chunk_id, ?) AS score FROM chunks)"
        " scored WHERE scored.score IS NOT NULL",
        "__fts_probe__",
    )


async def rebuild_fts_index(gateway: Any) -> None:
    """Drop and recreate the fts index over chunks(chunk_id, text).

    FTS indexes have no ALTER on DuckDB (W0 spike 6): rebuild means
    DROP + CREATE. A missing index makes the DROP raise CatalogException;
    only that state is suppressed. The interleaved two-ensure race (Wave-3
    finding 4) can create the index between this call's DROP and CREATE,
    so the CREATE raises 'already exists'. That race outcome is success
    only after the probe verifies the winning index serves chunks: docs
    count matches chunks and match_bm25 runs. Every other error propagates.
    """
    import duckdb

    with suppress(Exception):  # autoload may have it already; the CREATE is the arbiter
        await gateway.execute("LOAD fts")
    try:
        await gateway.execute("PRAGMA drop_fts_index('main.chunks')")
    except duckdb.CatalogException as drop_error:
        if "does not exist" not in str(drop_error).lower():
            raise
    try:
        await gateway.execute("PRAGMA create_fts_index('main.chunks', 'chunk_id', 'text')")
    except duckdb.CatalogException as create_error:
        if "already exists" not in str(create_error).lower():
            raise
        await _verify_chunks_fts_index(gateway)
