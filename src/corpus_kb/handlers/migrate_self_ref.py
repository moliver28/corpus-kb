"""Self-referencing table copy for the migrate-data ATTACH leg.

DuckDB checks foreign keys row by row as rows land and has no deferred
mode, so one INSERT fails when a child row precedes its parent in source
order (a real shadow_chunks failure in the Postgres-to-DuckDB leg). The
helpers here detect a table's self-references and insert parent-first in
passes. Split out of ``migrate_attach`` to keep that file under its size
ceiling.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from corpus_kb.errors import ConflictError
from corpus_kb.handlers.migrate_data import StreamConn
from corpus_kb.storage.sql_ident import quoted_identifier, sql_qualified


def target_pks(con: StreamConn, ref: str) -> tuple[str, ...]:
    """PK columns of one target table (mirror parity keeps them true on
    the source); empty when the table has no PK."""
    schema, bare = ref.rsplit(".", 1)
    rows = con.execute(
        "SELECT constraint_column_names FROM duckdb_constraints()"
        " WHERE database_name = current_database() AND schema_name = ?"
        " AND table_name = ? AND constraint_type = 'PRIMARY KEY'"
        " ORDER BY constraint_index LIMIT 1",
        [schema, bare],
    ).fetchall()
    if not rows or not isinstance(rows[0][0], (list, tuple)):
        return ()
    return tuple(str(name) for name in rows[0][0])


def self_fk_columns(con: StreamConn, bare: str, schema: str = "main") -> tuple[str, ...]:
    """Columns of one target table whose FK references the table itself."""
    rows = con.execute(
        "SELECT constraint_column_names FROM duckdb_constraints()"
        " WHERE database_name = current_database() AND schema_name = ?"
        " AND table_name = ? AND constraint_type = 'FOREIGN KEY'"
        " AND referenced_table = ?",
        [schema, bare, bare],
    ).fetchall()
    columns: list[str] = []
    for row in rows:
        names = row[0]
        if isinstance(names, (list, tuple)):
            columns.extend(str(name) for name in names)
    return tuple(columns)


def copy_self_ref_table(
    con: StreamConn,
    source_ref: str,
    target_ref: str,
    names: str,
    parts: str,
    self_fks: Sequence[str],
    pks: Sequence[str],
) -> int:
    """Parent-first multi-pass insert for a self-referencing table.

    Each pass inserts only rows whose parent is already present; a pass
    that adds nothing with rows left is a cycle or an orphan, refused
    loudly instead of copied lossily.
    """
    if not pks:
        raise ConflictError(
            "A self-referencing table has no primary key to order it by.",
            remediation="Give the mirror table a primary key, then retry.",
        )
    pk = quoted_identifier(pks[0])
    source = sql_qualified(source_ref)
    parent_ready = " AND ".join(
        f"(s.{quoted_identifier(column)} IS NULL"
        f" OR s.{quoted_identifier(column)}::VARCHAR IN (SELECT {pk} FROM {target_ref}))"
        for column in self_fks
    )
    insert = (
        f"INSERT INTO {target_ref} ({names}) SELECT {parts} FROM {source} AS s"
        f" WHERE s.{pk}::VARCHAR NOT IN (SELECT {pk} FROM {target_ref})"
        f" AND {parent_ready}"
    )

    def count(ref: str) -> int:
        row = con.execute(f"SELECT count(*) FROM {ref}").fetchone()
        return cast("int", row[0]) if row else 0

    source_count = count(source)
    while True:
        before = count(target_ref)
        con.execute(insert)
        after = count(target_ref)
        if after == source_count:
            return after
        if after == before:
            raise ConflictError(
                "A self-referencing row points at a parent the source does not have.",
                remediation="Repair the parent reference in the source, then retry.",
            )
