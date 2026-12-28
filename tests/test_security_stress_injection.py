"""Security stress: FTS/query injection and literal quoting.

Sanitized FTS strings stay bind parameters, DuckPGQ literals escape
through quote doubling, and the SQL route's read-only gate refuses
writes and multi-statement payloads before any database call. Errors
must not echo the raw SQL back in the envelope.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from starlette.testclient import TestClient

if TYPE_CHECKING:
    import duckdb

from corpus_kb.api.http import create_http_app
from corpus_kb.domain.models import SQLQuery
from corpus_kb.errors import WriteRefusedError
from corpus_kb.handlers.query_sql_guard import refuse_non_read
from corpus_kb.storage.dialect import sanitize_fts_query
from corpus_kb.storage.duckpgq import _literal, _literal_list

duckdb = pytest.importorskip("duckdb")


@pytest.fixture
def fts_con() -> Iterator[duckdb.DuckDBPyConnection]:
    """In-memory FTS connection; skipped when the extension is absent."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL fts")
        con.execute("LOAD fts")
    except duckdb.Error as exc:
        con.close()
        pytest.skip(f"the duckdb fts extension is not available: {exc}")
    con.execute("CREATE TABLE chunks(chunk_id VARCHAR, text VARCHAR)")
    con.execute("INSERT INTO chunks VALUES ('a', 'the needle handbook'), ('b', 'goodbye world')")
    con.execute(
        "PRAGMA create_fts_index('main.chunks', 'chunk_id', 'text',"
        " stemmer='porter', stopwords='english')"
    )
    try:
        yield con
    finally:
        con.close()


def _guard_getter():
    return _GuardHandler()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("-foo", "foo"),
        ("--foo --bar", "foo bar"),
        ("---", ""),
        ("-the", ""),
        ("hyphen-word", "hyphen-word"),
        ('"; DROP TABLE chunks; --', "DROP TABLE chunks"),
        ("50% of users", "50 users"),
        ("back\\slash", "back slash"),
        ("' OR 1=1 --", "1 1"),
    ],
)
def test_sanitize_fts_query_defuses_operators_and_punctuation(raw: str, expected: str) -> None:
    cleaned = sanitize_fts_query(raw)
    assert cleaned == expected
    assert not any(char in cleaned for char in "'\"\\%;")
    assert all(not token.startswith("-") for token in cleaned.split())


def test_fts_match_bm25_bound_queries_stay_isolated(fts_con: duckdb.DuckDBPyConnection) -> None:
    sql = (
        "SELECT chunk_id, fts_main_chunks.match_bm25(chunk_id, ?) AS score "
        "FROM chunks WHERE score IS NOT NULL ORDER BY chunk_id"
    )
    for raw in [
        "' OR 1=1 --",
        "needle'; DROP TABLE chunks; --",
        "50%",
        "back\\slash",
        '"needle"',
        "--needle",
    ]:
        cleaned = sanitize_fts_query(raw)
        assert "'" not in cleaned and ";" not in cleaned
        rows = fts_con.execute(sql, [cleaned]).fetchall()
        assert all(row[0] in {"a", "b"} for row in rows)
    assert [row[0] for row in fts_con.execute(sql, [sanitize_fts_query("needle")]).fetchall()] == [
        "a"
    ]
    assert [row[0] for row in fts_con.execute(sql, [sanitize_fts_query("goodbye")]).fetchall()] == [
        "b"
    ]
    count = fts_con.execute("SELECT count(*) FROM chunks").fetchone()
    assert count is not None and count[0] == 2


def test_duckpgq_literals_roundtrip_through_duckdb() -> None:
    con = duckdb.connect()
    try:
        payload = "x' OR 1=1 -- \\ ; DROP TABLE chunks"
        row = con.execute(f"SELECT {_literal(payload)}").fetchone()
        assert row == (payload,)
        values = ["plain", "a'b", "c\\d", "'; DROP TABLE entities; --"]
        rows = con.execute(f"SELECT [{_literal_list(values)}]").fetchone()
        assert rows is not None and list(rows[0]) == values
    finally:
        con.close()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE chunks",
        "'; DROP TABLE chunks; --",
        "WITH x AS (DELETE FROM chunks RETURNING *) SELECT * FROM x",
        "SELECT 1 /* ; DROP */; DELETE FROM chunks",
        "SELECT 1\n; UPDATE chunks SET text='x'",
    ],
)
def test_sql_guard_refuses_injection_payloads(sql: str) -> None:
    with pytest.raises(WriteRefusedError):
        refuse_non_read(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT 'DROP TABLE chunks'",
        "SELECT 1 -- DELETE FROM chunks",
    ],
)
def test_sql_guard_allows_reads_with_keywords_in_strings_and_comments(sql: str) -> None:
    refuse_non_read(sql)


class _GuardHandler:
    async def handle_sql_query(self, query: SQLQuery) -> list[dict[str, object]]:
        refuse_non_read(query.sql)
        return []


def test_sql_route_returns_typed_refusal_without_echoing_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.handlers import query_handler

    monkeypatch.setattr(query_handler, "get_query_handler", _guard_getter)
    client = TestClient(create_http_app(), raise_server_exceptions=False)
    response = client.post("/api/query/sql", json={"sql": "SELECT 1; DROP TABLE chunks"})
    assert response.status_code == 400
    payload = response.json()
    assert payload["error_type"] == "write_refused"
    assert "DROP TABLE" not in payload["error"]
