"""Query-bind trial and the degraded-rows driver of the install probe.

The bind trial repeats design §12.3 (bound values, 2560-float list, text
literal). The degraded rows measure the machine, not the model service:
lexical-only RRF search and write-only ingest statements on a fixture
DuckDB in the caller's scratch directory, deleted after the run. The
fixture constants and both timed rows live in ``ingest_row.py`` (Wave 2b
split); this module re-exports them for existing importers.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe.ingest_row import (
    CHUNK_TEXTS,
    DOC,
    INGEST_CHUNKS,
    QUERY,
    TENANT,
    seed_fixture,
    timed_ingest_row,
    timed_search_row,
)
from corpus_kb._setup.probe.writers import FINE_MS_EDGES, skip, stable_band

__all__ = [
    "CHUNK_TEXTS",
    "DOC",
    "INGEST_CHUNKS",
    "QUERY",
    "TENANT",
    "bind_trial",
    "degraded_rows",
]


def bind_trial() -> dict[str, Any]:
    """Bind-cost rows on this machine's DuckDB; skip when duckdb is absent."""
    try:
        import duckdb
    except ImportError:
        return skip("duckdb is not installed; the bind trial needs it.")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE probe_t (v INTEGER, s VARCHAR, f FLOAT[2560])")
    vector = [float(i % 7) / 7.0 for i in range(2560)]
    text = "[" + ", ".join(f"{v:.6f}" for v in vector) + "]"

    no_param = _timed_ms(lambda: con.execute("SELECT 1"))
    sql16 = "SELECT " + ", ".join(["?"] * 16)
    sixteen = _timed_ms(lambda: con.execute(sql16, [1] * 16))
    per_value = [(s - n) / 16.0 for s, n in zip(sixteen, no_param, strict=True)]
    list_ms = _timed_ms(lambda: con.execute("SELECT ?", [vector]), repeats=5)
    text_ms = _timed_ms(lambda: con.execute("SELECT ?", [text]), repeats=5)
    con.close()
    return {
        "per_value_ms_band": stable_band(per_value, FINE_MS_EDGES),
        "list_2560_ms_band": stable_band(list_ms, FINE_MS_EDGES),
        "text_vector_2560_ms_band": stable_band(text_ms, FINE_MS_EDGES),
        "duckdb_sql": "SELECT with 0, 1 and 16 bound values; one 2560-float list; one text literal",
        "source": "duckdb-in-memory",
    }


def _timed_ms(call: Any, repeats: int = 15) -> list[float]:
    """Sorted wall times of ``repeats`` calls, in milliseconds."""
    times = []
    for _ in range(repeats):
        started = time.perf_counter()
        call()
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    return times


def degraded_rows(out_dir: Path) -> dict[str, Any]:
    """Lexical-only search + write-only ingest rows on a fixture store."""
    try:
        import duckdb  # noqa: F401
    except ImportError:
        skip_row = skip("duckdb is not installed; the degraded rows need it.")
        return {"search_lexical_rrf": skip_row, "ingest_write_only": dict(skip_row)}
    try:
        return asyncio.run(_degraded_fixture_rows(out_dir))
    except (OSError, RuntimeError) as exc:
        reason = f"The degraded fixture store failed: {exc}"
        return {"search_lexical_rrf": skip(reason), "ingest_write_only": skip(reason)}


async def _degraded_fixture_rows(out_dir: Path) -> dict[str, Any]:
    """Build the fixture store, then time both degraded rows end-to-end."""
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
    from corpus_kb.storage.gateway import DuckDbGateway

    db = out_dir / "probe_degraded.duckdb"
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    try:
        await seed_fixture(gateway)
        search_row = await timed_search_row(gateway)
        ingest_row = await timed_ingest_row(gateway)
    finally:
        await gateway.close()
    db.unlink(missing_ok=True)
    return {"search_lexical_rrf": search_row, "ingest_write_only": ingest_row}
