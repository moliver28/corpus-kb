"""DuckDB migration 057: composite embedding-cache key safety (issue #548).

Builds the legacy sha256-only table in a temp DuckDB file, then runs the
real 057 migration file inside a transaction (the runner's contract).
Covers the upgrade, idempotent rerun, fail-loud backfill guards for
NULL/empty models, and the rollback mirror.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

duckdb = pytest.importorskip("duckdb")

_MIGRATIONS = Path(__file__).resolve().parent.parent / "src/corpus_kb/migrations_duckdb"
_FORWARD = _MIGRATIONS / "057_embedding_cache_composite_pk.sql"
_ROLLBACK = _MIGRATIONS / "rollback_057_embedding_cache_composite_pk.sql"
_DIM = 2560


def _legacy_db(tmp_path: Path, *, nullable_model: bool = False) -> Any:
    """A DuckDB file carrying the pre-057 table shape."""
    con = duckdb.connect(str(tmp_path / "legacy.duckdb"))
    model_sql = "model TEXT" if nullable_model else "model TEXT NOT NULL"
    con.execute(
        "CREATE TABLE embedding_cache_2560 ("
        "sha256 VARCHAR(64) PRIMARY KEY, "
        f"{model_sql}, "
        "vector FLOAT[2560] NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
    )
    return con


def _vector() -> list[float]:
    return [0.25] * _DIM


def _apply(con: Any, sql: str) -> None:
    """Run one migration file the way the runner does: one transaction."""
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(sql)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _pk_columns(con: Any) -> list[str]:
    rows = con.execute(
        "SELECT constraint_column_names FROM duckdb_constraints()"
        " WHERE table_name = 'embedding_cache_2560' AND constraint_type = 'PRIMARY KEY'"
    ).fetchall()
    assert len(rows) == 1
    columns = rows[0][0]
    return [str(column) for column in columns]


def _seed(con: Any, key: str, model: str | None) -> None:
    con.execute(
        "INSERT INTO embedding_cache_2560 (sha256, model, vector) VALUES (?, ?, ?)",
        [key, model, _vector()],
    )


def test_057_upgrades_legacy_rows_and_reruns_cleanly(tmp_path: Path) -> None:
    """The legacy sha256-only key rebuilds to (sha256, model) without loss."""
    con = _legacy_db(tmp_path)
    try:
        _seed(con, "a" * 64, "model-a")
        _seed(con, "b" * 64, "model-a")
        _apply(con, _FORWARD.read_text(encoding="utf-8"))
        assert _pk_columns(con) == ["sha256", "model"]
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (2,)

        # The same sha256 now coexists under a second model.
        _seed(con, "a" * 64, "model-b")
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (3,)

        # A direct rerun is a no-op rebuild that keeps every row.
        _apply(con, _FORWARD.read_text(encoding="utf-8"))
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (3,)
    finally:
        con.close()


@pytest.mark.parametrize("bad_model", [None, "", "   "])
def test_057_fails_loud_and_reruns_after_bad_model_fix(
    tmp_path: Path, bad_model: str | None
) -> None:
    """A NULL or blank legacy model aborts the rebuild and keeps rows intact."""
    con = _legacy_db(tmp_path, nullable_model=True)
    try:
        _seed(con, "c" * 64, bad_model)
        with pytest.raises(duckdb.Error, match="NULL or empty model"):
            _apply(con, _FORWARD.read_text(encoding="utf-8"))
        # The transaction rolled back: old key and row both survive.
        assert _pk_columns(con) == ["sha256"]
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (1,)

        con.execute("UPDATE embedding_cache_2560 SET model = 'model-fixed'")
        _apply(con, _FORWARD.read_text(encoding="utf-8"))
        assert _pk_columns(con) == ["sha256", "model"]
        assert con.execute("SELECT model FROM embedding_cache_2560").fetchone() == ("model-fixed",)
    finally:
        con.close()


def test_rollback_057_restores_single_key_or_fails_loud(tmp_path: Path) -> None:
    """Rollback keeps both rows safe: duplicate sha256 aborts, unique restores."""
    con = _legacy_db(tmp_path)
    try:
        _seed(con, "d" * 64, "model-a")
        _apply(con, _FORWARD.read_text(encoding="utf-8"))
        _seed(con, "d" * 64, "model-b")

        with pytest.raises(duckdb.Error, match="more than one model"):
            _apply(con, _ROLLBACK.read_text(encoding="utf-8"))
        assert _pk_columns(con) == ["sha256", "model"]
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (2,)

        con.execute("DELETE FROM embedding_cache_2560 WHERE model = 'model-b'")
        _apply(con, _ROLLBACK.read_text(encoding="utf-8"))
        assert _pk_columns(con) == ["sha256"]
        assert con.execute("SELECT count(*) FROM embedding_cache_2560").fetchone() == (1,)
    finally:
        con.close()
