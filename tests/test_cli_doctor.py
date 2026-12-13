"""The ``corpus-kb doctor`` CLI wrapper (issue #348).

The wrapper forwards ``--json`` to the installer's doctor and raises the
honest exit: 3 when the configured database is unreachable, 0 when it
answers. Offline by construction: the probes are faked at the
install-module seams, so no Postgres or Ollama is needed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from corpus_kb._setup import doctor_storage, install
from corpus_kb.cli import app

runner = CliRunner()


@pytest.fixture
def offline(monkeypatch: Any, tmp_path: Path) -> None:
    """Clean env, offline probes, a repo-root config.yaml with a DSN.

    The installer's loader is config-first (no env overrides), so the
    wrapper's probe target comes from the written file, not the env.
    """
    monkeypatch.chdir(tmp_path)
    for name in (
        "CORPUS_KB_DATABASE_URL",
        "CORPUS_KB_DATABASE_BACKEND",
        "CORPUS_KB_CONFIG",
        "CORPUS_KB_CONFIG_OVERLAY",
    ):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text(
        "database:\n"
        "  backend: postgres\n"
        "  connection_string:"
        " postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb\n",
        encoding="utf-8",
    )

    async def down_postgres(conn_str: str) -> tuple[bool, str]:
        return False, "connection refused"

    async def down_ollama(base_url: str) -> tuple[bool, str]:
        return False, "status 000"

    async def no_storage(config: dict[str, Any], conn_str: str, postgres_ok: bool) -> list[Any]:
        return []

    monkeypatch.setattr(install, "check_postgres", down_postgres)
    monkeypatch.setattr(install, "check_ollama", down_ollama)
    monkeypatch.setattr(doctor_storage, "storage_checks", no_storage)


def test_cli_doctor_exits_3_when_database_down(offline: None) -> None:
    """The wrapper raises the doctor's exit 3 instead of returning it."""
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 3, result.output


def test_cli_doctor_json_exits_0_when_database_up(offline: None, monkeypatch: Any) -> None:
    """``doctor --json`` prints the machine report and keeps exit 0."""

    async def up_postgres(conn_str: str) -> tuple[bool, str]:
        return True, "PostgreSQL 16.4"

    monkeypatch.setattr(install, "check_postgres", up_postgres)
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    levels = {check["name"]: check["level"] for check in report["checks"]}
    assert levels["Postgres"] == "OK"


@pytest.fixture
def driver_blocked(monkeypatch: Any) -> None:
    """The test sentinel: any ``import asyncpg`` now raises ImportError."""
    monkeypatch.setitem(sys.modules, "asyncpg", None)


@pytest.fixture
def offline_duckdb(monkeypatch: Any, tmp_path: Path) -> None:
    """Offline probes over a ``duckdb:///`` config (file checks stubbed)."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "CORPUS_KB_DATABASE_URL",
        "CORPUS_KB_DATABASE_BACKEND",
        "CORPUS_KB_CONFIG",
        "CORPUS_KB_CONFIG_OVERLAY",
    ):
        monkeypatch.delenv(name, raising=False)
    dsn = "duckdb:///" + str(tmp_path / "doctor.duckdb").replace("\\", "/")
    (tmp_path / "config.yaml").write_text(
        f"database:\n  backend: duckdb\n  connection_string: {dsn}\n",
        encoding="utf-8",
    )

    async def down_ollama(base_url: str) -> tuple[bool, str]:
        return False, "status 000"

    async def no_storage(config: dict[str, Any], conn_str: str, postgres_ok: bool) -> list[Any]:
        return []

    monkeypatch.setattr(install, "check_ollama", down_ollama)
    monkeypatch.setattr(doctor_storage, "storage_checks", no_storage)


def test_cli_doctor_names_the_missing_driver_when_postgres_backend(
    offline: None, driver_blocked: None, monkeypatch: Any
) -> None:
    """A base install (no asyncpg) degrades with the WARN; it never crashes.

    The W1-b P0: the probe used to die on its own import before the
    ``postgres_extra_check`` WARN rendered. The offline fixture patches
    ``check_postgres``, so the test restores the REAL probe first.
    """
    from corpus_kb._setup.setup_steps import check_postgres

    monkeypatch.setattr(install, "check_postgres", check_postgres)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 3, result.output
    assert "Postgres driver missing" in result.output
    assert "pip install" in result.output


def test_cli_doctor_duckdb_backend_runs_without_the_driver(
    offline_duckdb: None, driver_blocked: None
) -> None:
    """``backend: duckdb`` never touches the driver: the report renders, exit 0."""
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    assert "ModuleNotFoundError" not in result.output
    report = json.loads(result.output)
    levels = {check["name"]: check["level"] for check in report["checks"]}
    assert levels["Postgres"] == "INFO"


# ---------------------------------------------------------------------------
# The configured URL probes (#701)
# ---------------------------------------------------------------------------


def _clear_dsn_env(monkeypatch: Any) -> None:
    """Delete the DSN env vars the doctor's helpers read (CI exports them)."""
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    monkeypatch.delenv("CORPUS_KB_DATABASE_BACKEND", raising=False)


def test_doctor_conn_str_accepts_a_bare_duckdb_path(monkeypatch: Any) -> None:
    """A schema-less (bare) DuckDB file path is the supported shape (#701).

    The engine opens ``backend: duckdb`` with a bare file path everywhere;
    the doctor must probe that same DSN, not fail the pair.
    """
    from corpus_kb._setup.doctor_run import doctor_conn_str

    _clear_dsn_env(monkeypatch)
    config: dict[str, Any] = {
        "database": {"backend": "duckdb", "connection_string": "data/kb.duckdb"}
    }
    assert doctor_conn_str(config) == "duckdb:///data/kb.duckdb"


def test_doctor_conn_str_keeps_postgres_urls_unchanged(monkeypatch: Any) -> None:
    """A Postgres DSN passes through the doctor's resolution untouched."""
    from corpus_kb._setup.doctor_run import doctor_conn_str

    _clear_dsn_env(monkeypatch)
    dsn = "postgresql://corpus_user:pw@localhost:5433/corpus_kb"
    config: dict[str, Any] = {"database": {"backend": "postgres", "connection_string": dsn}}
    assert doctor_conn_str(config) == dsn


def test_doctor_conn_str_env_override_wins(monkeypatch: Any) -> None:
    """``CORPUS_KB_DATABASE_URL`` wins over the config DSN (the F-1 order, #701)."""
    from corpus_kb._setup.doctor_run import doctor_conn_str

    _clear_dsn_env(monkeypatch)
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", "duckdb:///env-path/env.duckdb")
    config: dict[str, Any] = {
        "database": {"backend": "duckdb", "connection_string": "data/kb.duckdb"}
    }
    assert doctor_conn_str(config) == "duckdb:///env-path/env.duckdb"


def test_doctor_conn_str_env_bare_path_gets_the_scheme(monkeypatch: Any) -> None:
    """A bare env path under backend duckdb gets the same scheme rule."""
    from corpus_kb._setup.doctor_run import doctor_conn_str

    _clear_dsn_env(monkeypatch)
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", "env-path/env.duckdb")
    config: dict[str, Any] = {"database": {"backend": "duckdb"}}
    assert doctor_conn_str(config) == "duckdb:///env-path/env.duckdb"


def test_doctor_ollama_url_env_override_wins(monkeypatch: Any) -> None:
    """``CORPUS_KB_OLLAMA_HOST`` is the probe target, not the default (#701).

    Production resolves the URL through ``load_config`` (the env merge);
    the test replays that merge with ``apply_env_overrides``.
    """
    from corpus_kb._setup.doctor_run import doctor_ollama_url
    from corpus_kb.config import apply_env_overrides

    monkeypatch.setenv("CORPUS_KB_OLLAMA_HOST", "http://192.168.1.50:11434")
    config: dict[str, Any] = {
        "database": {"backend": "duckdb", "connection_string": "kb.duckdb"},
        "embedding": {"base_url": "http://localhost:11434"},
    }
    apply_env_overrides(config)
    assert doctor_ollama_url(config) == "http://192.168.1.50:11434"


def test_doctor_ollama_url_falls_back_to_the_shipped_default() -> None:
    """No configured base_url answers the shipped default Ollama URL."""
    from corpus_kb._setup.doctor_run import doctor_ollama_url
    from corpus_kb._setup.install import DEFAULT_OLLAMA_URL

    assert doctor_ollama_url({}) == str(DEFAULT_OLLAMA_URL)


def test_cli_doctor_accepts_bare_duckdb_file_path(monkeypatch: Any, tmp_path: Path) -> None:
    """End to end: ``backend: duckdb`` with a bare file path probes green (#701).

    Regression for the false FAIL ``database.backend is duckdb, but the
    connection string is not a duckdb:/// file``: the runtime accepts the
    bare path (``config_conn_str`` prefixes the scheme), so the doctor
    must reach the file instead of failing the pair.
    """
    import duckdb

    monkeypatch.chdir(tmp_path)
    for name in (
        "CORPUS_KB_DATABASE_URL",
        "CORPUS_KB_DATABASE_BACKEND",
        "CORPUS_KB_CONFIG",
        "CORPUS_KB_CONFIG_OVERLAY",
    ):
        monkeypatch.delenv(name, raising=False)

    async def down_ollama(base_url: str) -> tuple[bool, str]:
        return False, "status 000"

    monkeypatch.setattr(install, "check_ollama", down_ollama)
    db_file = tmp_path / "kb.duckdb"
    with duckdb.connect(str(db_file)):
        pass
    (tmp_path / "config.yaml").write_text(
        "database:\n  backend: duckdb\n  connection_string: kb.duckdb\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    levels = {check["name"]: check["level"] for check in report["checks"]}
    assert "database config pair" not in levels
    assert levels["DuckDB file lock"] == "OK"
