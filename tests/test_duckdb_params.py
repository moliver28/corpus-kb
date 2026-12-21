"""The asyncpg-to-DuckDB SQL shim never rewrites literal text.

``map_pg_casts`` folds ``::uuid``/``::uuid[]``/``::jsonb`` onto the DuckDB
mirror's types. Text inside a string literal is opaque: a cast spelling
there is data, and rewriting it changes what the statement stores.
"""

from __future__ import annotations

from corpus_kb.storage.duckdb_params import map_pg_casts


def test_map_pg_casts_rewrites_real_casts() -> None:
    assert map_pg_casts("SELECT $1::uuid") == "SELECT $1::VARCHAR"
    assert map_pg_casts("SELECT $1::uuid[]") == "SELECT $1::VARCHAR[]"
    assert map_pg_casts("SELECT $1::jsonb") == "SELECT $1::JSON"


def test_map_pg_casts_leaves_single_quoted_literals_alone() -> None:
    sql = "SELECT 'x::uuid'::text"
    assert map_pg_casts(sql) == sql


def test_map_pg_casts_leaves_dollar_quoted_literals_alone() -> None:
    """A dollar-quoted body (``$$`` or ``$tag$``) is a literal, not SQL."""
    assert map_pg_casts("SELECT $$dollar::uuid$$") == "SELECT $$dollar::uuid$$"
    assert map_pg_casts("SELECT $body$a::jsonb$body$") == "SELECT $body$a::jsonb$body$"
