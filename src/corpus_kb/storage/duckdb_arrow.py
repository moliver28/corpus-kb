"""Arrow batch writes for the DuckDB lane (Wave 2b, engine latency pass).

One registered Arrow table plus one ``INSERT .. SELECT`` statement replaces
the per-row INSERT loop and the ``executemany`` shapes. The engine binds
every parameter tuple at about 0.8 ms a value (the §12.3 bind law), so a
210-row ingest write costs seconds as binds and about 3 ms as one Arrow
table (330x, design spike). Postgres is untouched here — its lane keeps the
asyncpg shapes (deferred #749).

The vectors ride as Arrow ``fixed_size_list<float32>[k]`` columns, which the
engine stores in ``FLOAT[k]`` directly: no string literal, no per-element
bind. Everything else rides Arrow-native (utf8, ints, bools, timestamps);
call sites name the columns that need an explicit SQL cast (``UUID``,
``JSON``, ...) in ``casts``.

Semantics contract (what a call site may rely on):

- The statement runs through the same gate as :meth:`execute`, so an open
  transaction scope owns it and an outside call commits alone.
- The status tag is the PG-format ``INSERT 0 <landed>`` (or ``UPDATE n``),
  built by :func:`duckdb_support._status_tag` — ``landed`` is the rows the
  engine actually stored after ``ON CONFLICT``.
- Guards match ``execute``: append-only table check and the
  ``corpus.``-qualification rejection run on the rendered SQL.
- A duplicate key inside one batch follows the engine's last-row-wins rule
  for ``DO UPDATE`` and first-row-lands rule for ``DO NOTHING`` (verified on
  DuckDB 1.5.x).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from corpus_kb.storage.duckdb_support import (
    _check_append_only,
    _reject_corpus_qualified,
    _status_tag,
)

if TYPE_CHECKING:  # function-local at runtime (program rule 9: deptry-visible)
    import duckdb

__all__ = ["DuckDbArrowMixin"]


if TYPE_CHECKING:
    from corpus_kb.storage.duckdb_tx import RunSyncFn


class DuckDbArrowMixin:
    """Arrow write legs on the DuckDB gateway (mixin so duckdb_gateway.py
    keeps its size ceiling; the attribute contract matches DuckDbTxMixin)."""

    if TYPE_CHECKING:  # set by DuckDbGateway.__init__ (the tx-mixin contract)
        _statement_gate: Any
        _run_sync: RunSyncFn

    async def arrow_insert(
        self,
        table: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        casts: Mapping[str, str] | None = None,
        conflict_sql: str = "",
        vector_columns: Mapping[str, int] | None = None,
        select_sql: str | None = None,
        columns: Sequence[str] | None = None,
    ) -> str:
        """Insert ``rows`` as ONE Arrow-table ``INSERT .. SELECT`` statement.

        ``casts`` maps column name to a SQL type for an explicit ``CAST``
        in the SELECT list (``JSON``, ``UUID``, ...); ``vector_columns``
        maps a column to its fixed float width (``FLOAT[k]`` — the Arrow
        column is ``fixed_size_list<float32>[k]``, no string literal);
        ``conflict_sql`` carries the verbatim ``ON CONFLICT`` suffix.
        ``select_sql`` replaces the built flat SELECT when the write needs
        a join or a narrower projection; it must carry ``{view}`` and
        yield exactly the insert columns, in order. ``columns`` names the
        insert targets when they differ from the row keys (a joined
        SELECT may consume helper keys the target table lacks).
        """
        if not rows:
            return "INSERT 0 0"
        first = rows[0]
        columns = list(columns if columns is not None else first)
        cast_map = casts or {}
        if select_sql is None:
            select_sql = ", ".join(
                f"CAST({column} AS {cast_map[column]})" if column in cast_map else column
                for column in columns
            )
            from_clause = "FROM {view}"
        else:
            from_clause = ""
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"SELECT {select_sql} {from_clause} {conflict_sql}".rstrip()
        )
        return await self._arrow_write(sql, table, rows, vector_columns=vector_columns)

    async def arrow_update(
        self,
        sql_template: str,
        table: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        vector_columns: Mapping[str, int] | None = None,
    ) -> str:
        """Run one ``UPDATE .. FROM {view}`` over an Arrow table of ``rows``.

        ``sql_template`` is caller-owned UPDATE SQL with a ``{view}``
        placeholder where the registered Arrow table name goes. The same
        gates as :meth:`arrow_insert` run on the rendered statement.
        """
        if not rows:
            return "UPDATE 0"
        return await self._arrow_write(sql_template, table, rows, vector_columns=vector_columns)

    async def _arrow_write(
        self,
        sql_template: str,
        table: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        vector_columns: Mapping[str, int] | None,
    ) -> str:
        """Build the Arrow table, register it, run the statement, tag it."""
        _reject_corpus_qualified(table)
        view = f"_arrow_batch_{uuid.uuid4().hex[:12]}"
        sql = sql_template.format(view=view)
        _check_append_only(sql)
        async with self._statement_gate():
            return await self._run_sync(
                lambda conn: _arrow_write_sync(conn, sql, view, rows, vector_columns or {})
            )


def _arrow_write_sync(
    conn: duckdb.DuckDBPyConnection,
    sql: str,
    view: str,
    rows: Sequence[Mapping[str, Any]],
    vector_columns: Mapping[str, int],
) -> str:
    """Register the Arrow table, run ``sql``, unregister, return the tag.

    pyarrow stays function-local: the base install imports this module for
    the gateway mixin, and the boot path must not pay the pyarrow import
    until the first Arrow write (Wave 0c cold-import program).
    """
    import pyarrow as pa

    columns = list(rows[0])
    arrow_columns: dict[str, Any] = {}
    for column in columns:
        values = [row[column] for row in rows]
        width = vector_columns.get(column)
        if width is not None:
            if any(item is None for item in values):
                # Row-level nulls cannot ride the flat builder; the
                # fixed-width list type maps to FLOAT[k] the same way.
                arrow_columns[column] = pa.array(values, type=pa.list_(pa.float32(), width))
            else:
                flat = [item for row in values for item in row]
                f32 = pa.array(flat, type=pa.float32())
                arrow_columns[column] = pa.FixedSizeListArray.from_arrays(f32, width)
        elif values and all(item is None for item in values):
            arrow_columns[column] = pa.nulls(len(values), type=pa.string())
        else:
            arrow_columns[column] = pa.array(values)
    conn.register(view, pa.table(arrow_columns))
    try:
        conn.execute(sql)
        return _status_tag(sql, conn)
    finally:
        conn.unregister(view)
