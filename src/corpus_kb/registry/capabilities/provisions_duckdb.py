"""The DuckDB-side provisions moved from ``_setup`` (F1 move set).

``ensure_duckdb_extra`` (H7), ``duckdb_extra_needed`` (the find_spec
check), and ``preinstall_extensions`` (H8) moved verbatim; the bodies
resolve their collaborators at module scope here, so tests patch them
in one place. ``_setup.setup_duckdb`` and
``_setup.setup_duckdb_extensions`` re-export the names.
"""

from __future__ import annotations

import subprocess
from contextlib import closing

from corpus_kb._setup.deps_install import package_install_args, package_install_command
from corpus_kb.install_layout import extra_install_args, extra_install_command, extra_install_cwd


def duckdb_extra_needed() -> bool:
    """True when the duckdb python package is missing from this environment."""
    import importlib.util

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


#: (extension, required) — installed best-effort before first use.
INSTALL_EXTENSIONS: tuple[tuple[str, bool], ...] = (("fts", True), ("vss", False))

#: Prebuilt per-extension statements (the names are repo constants).
EXTENSION_SQL: dict[str, tuple[str, str]] = {
    "fts": ("INSTALL fts", "LOAD fts"),
    "vss": ("INSTALL vss", "LOAD vss"),
}


def preinstall_extensions() -> int:
    """INSTALL + LOAD fts (vss best-effort); failures print the vendoring fix."""
    print("[Step 4/5] Pre-installing the fts extension (downloads once)...")
    import duckdb

    exit_code = 0

    with closing(duckdb.connect(":memory:")) as con:
        for name, required in INSTALL_EXTENSIONS:
            try:
                install_sql, load_sql = EXTENSION_SQL[name]
                con.execute(install_sql)
                con.execute(load_sql)
            except Exception:
                print(f"  could not download {name}. Offline vendoring:")
                print(f"    On an online machine, run INSTALL {name} with duckdb.")
                print("    Copy the extension file into the folder set as extension_directory.")
                if required:
                    print(f"  Search needs {name}. Fix it, then re-run setup --backend duckdb.")
                    exit_code = 1
                else:
                    print(f"  {name} is optional. The system runs without it.")
            else:
                print(f"  {name}: installed")
    return exit_code


__all__ = [
    "EXTENSION_SQL",
    "INSTALL_EXTENSIONS",
    "duckdb_extra_needed",
    "ensure_duckdb_extra",
    "preinstall_extensions",
]
