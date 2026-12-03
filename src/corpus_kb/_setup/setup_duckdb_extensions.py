"""The DuckDB extension pre-install step (zero-drift split of setup_duckdb).

INSTALL + LOAD the repo's DuckDB extensions before first use (program
rule 7 split: ``setup_duckdb.py`` sits at its line ceiling). fts is
required (search degrades without it); vss is optional. A failed
download prints the offline vendoring fix instead of failing.
"""

from __future__ import annotations

from contextlib import closing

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


__all__ = ["EXTENSION_SQL", "INSTALL_EXTENSIONS", "preinstall_extensions"]
