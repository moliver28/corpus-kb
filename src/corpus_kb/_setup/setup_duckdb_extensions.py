"""The DuckDB extension pre-install step (zero-drift split of setup_duckdb).

INSTALL + LOAD the repo's DuckDB extensions before first use (program
rule 7 split: ``setup_duckdb.py`` sits at its line ceiling). The body
moved into the capability table (moving-parts F1):
``corpus_kb.registry.capabilities.provisions`` owns ``preinstall_extensions``
and the extension constants now, and this module re-exports the names
so the historical import path keeps working. fts is required (search
degrades without it); vss is optional. A failed download prints the
offline vendoring fix instead of failing.
"""

from __future__ import annotations

from corpus_kb.registry.capabilities.provisions_duckdb import (
    EXTENSION_SQL,
    INSTALL_EXTENSIONS,
    preinstall_extensions,
)

__all__ = ["EXTENSION_SQL", "INSTALL_EXTENSIONS", "preinstall_extensions"]
