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


def test_map_pg_casts_masks_single_quoted_escape_strings() -> None:
    """``E'...'`` honors backslash escapes, so ``\\'`` never ends the literal."""
    sql = "SELECT E'it\\'s ::uuid'"
    assert map_pg_casts(sql) == sql


def test_map_pg_casts_masks_double_quoted_escape_strings() -> None:
    """``E"..."`` carries the same backslash-escape rule as ``E'...'``."""
    sql = 'SELECT E"say \\"hi ::uuid"'
    assert map_pg_casts(sql) == sql


def test_map_pg_casts_ignores_quotes_and_dollar_tags_in_line_comments() -> None:
    """Comment text is not SQL: a stray quote or ``$$`` there masks nothing."""
    sql = "-- it's an open $$ quote\nSELECT $1::uuid"
    assert map_pg_casts(sql) == "-- it's an open $$ quote\nSELECT $1::VARCHAR"


def test_map_pg_casts_ignores_quotes_and_dollar_tags_in_block_comments() -> None:
    sql = "/* it's $$ */ SELECT $1::uuid"
    assert map_pg_casts(sql) == "/* it's $$ */ SELECT $1::VARCHAR"


def test_map_pg_casts_does_not_open_a_comment_inside_a_literal() -> None:
    """A ``/*`` inside a string literal is data, never a comment opener."""
    sql = "SELECT '/*' AS opener, $1::uuid"
    assert map_pg_casts(sql) == "SELECT '/*' AS opener, $1::VARCHAR"


def test_map_pg_casts_keeps_a_dollar_tagged_body_whole() -> None:
    """The body ends at its own tag, quotes and casts inside stay data."""
    sql = "SELECT $tag$it's ::jsonb$tag$, $1::uuid"
    assert map_pg_casts(sql) == "SELECT $tag$it's ::jsonb$tag$, $1::VARCHAR"
