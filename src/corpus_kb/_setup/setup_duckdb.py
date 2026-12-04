"""``corpus-kb setup --backend duckdb``: the no-Docker one-command path.

Storage portability program §9 (switch UX, step 3): provision the
analytics ``.duckdb`` file, apply ``migrations_duckdb`` through the
SHARED migrate runner (``_setup.migrate.run_migrations``), provision the
SQLite event-store sidecar through the ONE path helper
(``storage.duckdb_support.events_sidecar_path``), pre-install the ``fts``
extension, and write the config pair (``database.backend`` + DSN) into
the local ``config.yaml``. The config write runs LAST and only when every prior step
succeeded — a failed run never flips a working config. The Postgres path in
``install.setup_cmd`` is untouched; ``--dry-run`` previews every step without touching disk.

One confirmation covers the run (the steps are local files plus one
surgical config edit), unlike the per-phase Postgres confirmations.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

from corpus_kb._setup.config_writeback import config_write_target, write_database_pair
from corpus_kb._setup.deps_install import package_install_args, package_install_command
from corpus_kb._setup.setup_common import install_surface
from corpus_kb._setup.setup_duckdb_extensions import preinstall_extensions
from corpus_kb.install_layout import (
    extra_install_args,
    extra_install_command,
    extra_install_cwd,
)
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, events_sidecar_path

#: The default analytics file, relative to the working directory.
DEFAULT_DUCKDB_FILE = "corpus.duckdb"


def resolve_duckdb_dsn(config: dict[str, Any], dsn_arg: str) -> str:
    """The analytics DSN: --dsn (path or duckdb:///), else config, else default.

    A bare relative --dsn path is resolved to ABSOLUTE before the DSN is
    built: ``events_sidecar_path`` normalizes through the URL-stripped
    path, and a relative input would put the sidecar at the drive root,
    beside nothing. Absolute inputs (and a config DSN the user wrote)
    pass through unchanged.
    """
    if dsn_arg:
        if "://" in dsn_arg:
            return dsn_arg
        return duckdb_path_to_conn_string(str(Path(dsn_arg).resolve()))
    configured = str((config.get("database") or {}).get("connection_string") or "")
    if configured.startswith("duckdb:"):
        return configured
    return duckdb_path_to_conn_string(str(Path(DEFAULT_DUCKDB_FILE).resolve()))


def duckdb_extra_needed() -> bool:
    """True when the duckdb python package is missing from this environment."""
    return importlib.util.find_spec("duckdb") is None


def ensure_duckdb_extra(with_dev: bool = False) -> int:
    """Ensure the Python side: the dev install with ``--with-dev``, then
    the ``[duckdb]`` extra when missing (layout-aware, W1-a item 1)."""
    if with_dev:
        print(f"[Step 1/5] Installing Python dependencies: {package_install_command(True)}")
        result = subprocess.run(package_install_args(True), cwd=extra_install_cwd(), check=False)
        if result.returncode:
            print("  ERROR: the dev install failed. Read the pip output above.")
            return result.returncode
    if not duckdb_extra_needed():
        print("[Step 1/5] duckdb python package: already installed")
        return 0
    print(f"[Step 1/5] Installing the duckdb python package: {extra_install_command('duckdb')}")
    result = subprocess.run(
        extra_install_args("duckdb"),
        cwd=extra_install_cwd(),
        check=False,
    )
    if result.returncode:
        print("  ERROR: the duckdb package did not install. Read the pip output above.")
    return result.returncode


async def provision_analytics(dsn: str) -> int:
    """Create the .duckdb file and apply migrations_duckdb (shared runner).

    The migrate runner is imported at call time: its module graph keeps
    the Postgres branch importable, and the DuckDB path must not require
    asyncpg (the ``[postgres]`` extra target).
    """
    print(f"[Step 2/5] Analytics file and migrations: {dsn}")
    try:
        from corpus_kb._setup.migrate import run_migrations

        await run_migrations(dsn)
    except Exception as exc:
        print(f"  ERROR: migrations failed: {exc}")
        print("  Fix the cause, then re-run corpus-kb setup --backend duckdb.")
        return 1
    return 0


def _sidecar_has_events(sidecar: str) -> bool:
    """True when the sidecar file already holds the library's event tables."""
    with closing(sqlite3.connect(sidecar)) as con:
        rows = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return "stored_events" in {str(row[0]) for row in rows}


def provision_sidecar(dsn: str) -> int:
    """Create the SQLite event store beside the .duckdb (library-owned schema)."""
    print("[Step 3/5] Event store sidecar (SQLite):")
    try:
        sidecar = events_sidecar_path(dsn)
    except Exception as exc:
        print(f"  ERROR: {exc}")
        return 1
    try:
        already = Path(sidecar).exists() and _sidecar_has_events(sidecar)
    except sqlite3.Error:
        already = False
    if already:
        print(f"  already provisioned: {sidecar}")
        return 0
    try:
        from corpus_kb.domain.application import close_app, get_app

        get_app(dsn, backend="duckdb")
        close_app(("duckdb", dsn))
    except Exception as exc:
        print(f"  ERROR: could not create the event store: {exc}")
        return 1
    print(f"  created: {sidecar}")
    return 0


def write_config_pair(config_path: Path, dsn: str) -> int:
    """Write database.backend: duckdb + the DSN into the local config.yaml."""
    print(f"[Step 5/5] Writing {config_path} (database.backend: duckdb)...")
    try:
        print(f"  {write_database_pair(config_path, 'duckdb', dsn)}")
    except ValueError as exc:
        print(f"  ERROR: {exc}")
        return 1
    return 0


def print_duckdb_plan(
    dsn: str, sidecar: str, config_path: Path, extra_needed: bool, with_dev: bool = False
) -> None:
    """The exact steps an apply run would execute. Prints only.

    Step 1 names this layout's package install command (the W1-a
    authority in ``deps_install``). The apply run finds the package
    installed (the CLI itself runs from it) and pip-runs the missing
    ``[duckdb]`` extra; ``--with-dev`` applies the dev install first.
    """
    steps: list[str] = [f"install the Python package: run: {package_install_command(with_dev)}"]
    if extra_needed:
        steps.append(f"install the duckdb python package: run: {extra_install_command('duckdb')}")
    else:
        steps.append("keep the installed duckdb python package")
    steps.append(f"create the analytics file and apply migrations: {dsn}")
    steps.append(f"create the SQLite event store: {sidecar}")
    steps.append("pre-install the fts extension (downloads once; vss optional)")
    steps.append(f"write {config_path}: database.backend: duckdb + connection_string")
    print("\nThis plan would:")
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}")
    print("\nThis was a dry run. Re-run without --dry-run to make changes.")
    print("========================\n")


async def setup_duckdb_cmd(
    config: dict[str, Any], dry_run: bool, dsn_arg: str = "", with_dev: bool = False
) -> int:
    """The ``setup --backend duckdb`` flow (§9: setup without Docker)."""
    install = install_surface()  # the confirm seam (tests patch install.confirm)

    dsn = resolve_duckdb_dsn(config, dsn_arg)
    try:
        sidecar = events_sidecar_path(dsn)
    except Exception as exc:
        print(f"\nERROR: {exc}")
        return 1
    config_path = config_write_target()

    print("\n=== Corpus-KB DuckDB Setup ===")
    print(f"Analytics file: {dsn}")
    print(f"Event store:    {sidecar}")
    print(f"Config file:    {config_path}")
    if dry_run:
        print_duckdb_plan(dsn, sidecar, config_path, duckdb_extra_needed(), with_dev)
        return 0

    if not install.confirm("Setup will create the two files above and edit the config file."):
        print("Stopped. Nothing was changed.")
        return 0

    exit_code = ensure_duckdb_extra(True) if with_dev else ensure_duckdb_extra()
    # Short-circuit on the FIRST failure (never leave a half store or sidecar).
    if not exit_code:
        exit_code = await provision_analytics(dsn)
    if not exit_code:
        exit_code = provision_sidecar(dsn)
    if not exit_code:
        exit_code = preinstall_extensions()
    if exit_code:
        # The config write is the ONE destructive step: a failed run must
        # never flip a working database block to this file.
        print("Setup failed. The config was not changed.")
        return exit_code
    exit_code = write_config_pair(config_path, dsn)

    print("\nNext steps:")
    print("  corpus-kb doctor   - check the install")
    print("  corpus-kb start    - serve the tools")
    print("Back up the .duckdb file and its .events.db sidecar together.")
    print("========================\n")
    return exit_code


__all__ = [
    "DEFAULT_DUCKDB_FILE",
    "duckdb_extra_needed",
    "ensure_duckdb_extra",
    "preinstall_extensions",
    "provision_analytics",
    "provision_sidecar",
    "resolve_duckdb_dsn",
    "setup_duckdb_cmd",
    "write_config_pair",
]
