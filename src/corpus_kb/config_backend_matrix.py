"""Config-leaf x backend declaration matrix (PR-9 rule 12): keys|behavior|reader|note|token|bind.

``scripts/config_backend_parity_gate.py`` fails on set drift, a missing reader grep
token, or an unbound refusal row. Data + stdlib only; the records live in
``config_backend_matrix_records`` (split when this file hit the 250-line
ceiling), which the PyYAML-only validate job may load straight from its
path — hence the dual import below.
"""

from __future__ import annotations

import importlib
from typing import NamedTuple

try:
    from corpus_kb.config_backend_matrix_records import RAW_RECORDS
except ImportError:  # the path-loaded context (no corpus_kb package)
    RAW_RECORDS = importlib.import_module("config_backend_matrix_records").RAW_RECORDS

POSTGRES, DUCKDB, BOTH = ("postgres",), ("duckdb",), ("postgres", "duckdb")


class ConfigBackendRow(NamedTuple):
    key: str
    backends: tuple[str, ...]
    behavior: str
    reader: str
    note: str
    token: str = ""
    bind: str = ""


def _parse_rows() -> tuple[ConfigBackendRow, ...]:
    """Expand the ``RAW_RECORDS`` pipe records into one row per leaf key."""
    rows: list[ConfigBackendRow] = []
    for record in RAW_RECORDS:
        keys, behavior, reader, note, token, bind = record.split("|")
        if behavior == "duckdb-only":
            backends = DUCKDB
        elif behavior.startswith("refused"):
            backends = POSTGRES
        else:
            backends = BOTH
        for key in keys.split():
            rows.append(ConfigBackendRow(key, backends, behavior, reader, note, token, bind))
    return tuple(rows)


def matrix_rows() -> tuple[ConfigBackendRow, ...]:
    """Every config-leaf declaration row, in declaration order."""
    return _parse_rows()


def declared_leaf_keys() -> tuple[str, ...]:
    """Every declared dotted leaf key (the known-key inventory)."""
    return tuple(row.key for row in matrix_rows())
