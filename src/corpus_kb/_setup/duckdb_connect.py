"""Bounded DuckDB connect for the migration runner (RB-10).

A concurrent migrator can hold the DuckDB file lock for the duration of its
run. Lock conflicts retry with a bounded backoff; anything else (and the
final lock failure) maps through ``map_connect_error`` so callers get the
typed ``DatabaseUnavailableError`` with its remediation.
"""

from __future__ import annotations

import time

import duckdb

#: 30 attempts with exponential backoff capped at 0.2 s (~5.3 s total)
#: covers a normal migration run, then surfaces the typed error.
DUCKDB_CONNECT_ATTEMPTS = 30
DUCKDB_CONNECT_INITIAL_DELAY = 0.02
DUCKDB_CONNECT_MAX_DELAY = 0.2


def connect_duckdb_for_migration(path: str) -> duckdb.DuckDBPyConnection:
    """Open the DuckDB migration connection through ``map_connect_error``."""
    from corpus_kb.storage.duckdb_support import is_duckdb_lock_error, map_connect_error

    delay = DUCKDB_CONNECT_INITIAL_DELAY
    for attempt in range(1, DUCKDB_CONNECT_ATTEMPTS + 1):
        try:
            return duckdb.connect(path)
        except Exception as exc:
            if not is_duckdb_lock_error(exc) or attempt == DUCKDB_CONNECT_ATTEMPTS:
                mapped = map_connect_error(exc)
                if mapped is exc:
                    raise
                raise mapped from exc
            time.sleep(delay)
            delay = min(delay * 2, DUCKDB_CONNECT_MAX_DELAY)
    raise AssertionError("unreachable: the bounded connect loop always returns or raises")
