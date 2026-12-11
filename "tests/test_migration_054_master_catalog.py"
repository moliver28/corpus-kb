"""Migration 054 pin: the master catalog view answers real doc counts.

Applies the full DuckDB set to an empty file, seeds two projects with
one cross-project claim (A's document claimed into B), reads the
``slug, description, doc_count, chunk_count, date_min, date_max``
columns of ``master_project_index``, then applies rollback 054 and
checks the develop columns return.
"""

from __future__ import annotations

import datetime
import importlib.resources as resources
from pathlib import Path

import pytest

from corpus_kb._setup.migrate import DUCKDB_DSN_PREFIX, duckdb_dsn_to_path, run_duckdb_migrations

pytest.importorskip("duckdb")

_MIGRATIONS = resources.files("corpus_kb") / "migrations_duckdb"

_TENANT = "t-catalog"
_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_WHEN = datetime.datetime(2026, 1, 15, 12, 0)


@pytest.fixture()
def catalog_dsn(tmp_path: Path) -> str:
    """A migrated DuckDB file seeded with two projects and one claim."""
    dsn = f"{DUCKDB_DSN_PREFIX}{(tmp_path / 'catalog.duckdb').as_posix()}"
    run_duckdb_migrations(dsn)
    import duckdb

    con = duckdb.connect(duckdb_dsn_to_path(dsn))
    try:
        con.execute(
            "INSERT INTO research_projects (project_id, tenant_id, name, slug, description)"
            " VALUES (?, ?, ?, ?, ?)",
            (_A, _TENANT, "project-a", "project-a", None),
        )
        con.execute(
            "INSERT INTO research_projects (project_id, tenant_id, name, slug, description)"
            " VALUES (?, ?, ?, ?, ?)",
            (_B, _TENANT, "project-b", "project-b", "Alpha study"),
        )
        con.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, project_id, title, document_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("doc-a1", _TENANT, "s-a1", _A, "Doc A1", _WHEN),
        )
        con.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, project_id, title, document_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("doc-b1", _TENANT, "s-b1", _B, "Doc B1", None),
        )
        con.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, project_id, title, document_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("doc-b2", _TENANT, "s-b2", _B, "Doc B2", None),
        )
        con.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            ("c-a1-1", _TENANT, "doc-a1", 0, "alpha"),
        )
        con.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            ("c-a1-2", _TENANT, "doc-a1", 1, "beta"),
        )
        con.execute(
            "INSERT INTO project_claims (tenant_id, project_id, doc_id, source_project_id)"
            " VALUES (?, ?, ?, ?)",
            (_TENANT, _B, "doc-a1", _A),
        )
        con.commit()
    finally:
        con.close()
    return dsn


def _view_rows(dsn: str) -> dict[str, tuple[object, ...]]:
    """The master catalog rows, keyed by slug."""
    import duckdb

    con = duckdb.connect(duckdb_dsn_to_path(dsn))
    try:
        rows = con.execute(
            "SELECT slug, description, doc_count, chunk_count, date_min, date_max,"
            " origin_doc_count FROM master_project_index ORDER BY slug"
        ).fetchall()
    finally:
        con.close()
    return {row[0]: row for row in rows}


def test_master_project_index_counts(catalog_dsn: str) -> None:
    """doc_count counts claims; origin_doc_count counts owned documents."""
    rows = _view_rows(catalog_dsn)
    a = rows["project-a"]
    b = rows["project-b"]
    # A owns doc-a1 (1 owned doc, 2 chunks) and claims nothing.
    assert (a[2], a[3], a[6]) == (0, 0, 1)
    assert (a[4], a[5]) == (None, None)
    # B owns two documents and claims A's doc-a1: doc_count 1, chunks 2.
    assert (b[2], b[3], b[6]) == (1, 2, 2)
    # The claimed document carries the only known date (the view casts to DATE).
    expected_date = datetime.date(2026, 1, 15)
    assert (b[4], b[5]) == (expected_date, expected_date)
    # The description column round-trips.
    assert a[1] is None
    assert b[1] == "Alpha study"


def test_rollback_054_restores_develop_view(catalog_dsn: str) -> None:
    """Rollback 054 brings back the develop columns and keeps the column."""
    import duckdb

    con = duckdb.connect(duckdb_dsn_to_path(catalog_dsn))
    try:
        con.sql(
            _MIGRATIONS.joinpath("rollback_054_master_catalog.sql").read_text(encoding="utf-8")
        )
        columns = {
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'master_project_index'"
            ).fetchall()
        }
        assert columns == {
            "tenant_id",
            "project_id",
            "name",
            "slug",
            "origin_doc_count",
            "claim_doc_count",
            "last_activity_ts",
        }
        # The additive research_projects.description column stays.
        project_columns = {
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'research_projects'"
            ).fetchall()
        }
        assert "description" in project_columns
    finally:
        con.close()
