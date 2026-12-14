"""A DuckDB doctor run must never import asyncpg (bundled install has no Postgres extra)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import duckdb

from corpus_kb._setup.doctor_project_tables import project_tables_check


def test_duckdb_backend_argument_beats_a_config_without_the_key(tmp_path: Path) -> None:
    path = tmp_path / "t.duckdb"
    duckdb.connect(str(path)).close()
    saved = sys.modules.pop("asyncpg", None)
    try:
        check = asyncio.run(project_tables_check({}, f"duckdb:///{path}", backend="duckdb"))
    finally:
        if saved is not None:
            sys.modules["asyncpg"] = saved
    assert "asyncpg" not in check.detail
