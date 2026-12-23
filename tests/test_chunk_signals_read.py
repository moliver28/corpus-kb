"""The chunk-signals read (issue #361) on the DuckDB gateway.

``chunk_signals`` already stores per-chunk analysis and pooling output
(migrations 012/015). This module proves the new read op returns those
rows honestly: tenant-scoped, deterministically ordered, filtered by
code, and bounded by the window. DuckDB is the hermetic engine here;
the deep parity gate runs the same shared function on every surface.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from corpus_kb._setup.migrate import run_duckdb_migrations
from corpus_kb.errors import ValidationError
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.tools.chunk_signal_tools import signals_for_chunk

TENANT = UUID("00000000-0000-0000-0000-000000000001")
OTHER_TENANT = UUID("00000000-0000-0000-0000-000000000002")


async def _gateway(tmp_path: Path) -> DuckDbGateway:
    """One migrated DuckDB file behind the gateway."""
    dsn = duckdb_path_to_conn_string(tmp_path / "signals.duckdb")
    run_duckdb_migrations(dsn)
    return await DuckDbGateway.connect(dsn)


async def _seed(
    gw: DuckDbGateway,
    chunk_id: UUID,
    code_id: str,
    signal: str,
    score: float | None,
    detail: str,
    tenant_id: UUID = TENANT,
) -> None:
    """One stored chunk_signals row (the write side already exists)."""
    await gw.execute(
        "INSERT INTO chunk_signals (chunk_id, code_id, tenant_id, signal, score, detail)"
        " VALUES ($1, $2, $3, $4, $5, $6)",
        str(chunk_id),
        code_id,
        str(tenant_id),
        signal,
        score,
        detail,
    )


async def test_signals_for_chunk_returns_stored_rows(tmp_path: Path) -> None:
    """Only this chunk's rows for this tenant answer, ordered by code+signal."""
    gw = await _gateway(tmp_path)
    chunk = uuid4()
    await _seed(gw, chunk, "C2", "vector", 0.25, "sim=0.2500")
    await _seed(gw, chunk, "C1", "keyword", 1.0, "hits=3")
    await _seed(gw, uuid4(), "C1", "vector", 0.9, "another chunk")
    await _seed(gw, chunk, "C1", "vector", 0.5, "another tenant", tenant_id=OTHER_TENANT)
    try:
        out = await signals_for_chunk(gw, str(chunk), tenant_id=str(TENANT))
    finally:
        await gw.close()
    assert out["status"] == "success"
    rows = out["result"]
    assert isinstance(rows, list)
    assert [(row["code_id"], row["signal"]) for row in rows] == [
        ("C1", "keyword"),
        ("C2", "vector"),
    ]
    assert rows[0]["score"] == 1.0
    assert rows[1]["detail"] == "sim=0.2500"
    assert all(row["chunk_id"] == str(chunk) for row in rows)


async def test_signals_for_chunk_filters_code_and_windows(tmp_path: Path) -> None:
    """The optional code filter and the limit/offset window both apply."""
    gw = await _gateway(tmp_path)
    chunk = uuid4()
    await _seed(gw, chunk, "C1", "keyword", 1.0, "a")
    await _seed(gw, chunk, "C1", "vector", 0.8, "b")
    await _seed(gw, chunk, "C2", "vector", 0.4, "c")
    try:
        filtered = await signals_for_chunk(gw, str(chunk), code_id="C1")
        page = await signals_for_chunk(gw, str(chunk), limit=1, offset=1)
    finally:
        await gw.close()
    assert [row["code_id"] for row in filtered["result"]] == ["C1", "C1"]
    assert len(page["result"]) == 1


async def test_signals_for_chunk_rejects_bad_input(tmp_path: Path) -> None:
    """A malformed id or window is the typed validation error everywhere."""
    gw = await _gateway(tmp_path)
    try:
        with pytest.raises(ValidationError):
            await signals_for_chunk(gw, "not-a-uuid")
        with pytest.raises(ValidationError):
            await signals_for_chunk(gw, str(uuid4()), limit=0)
    finally:
        await gw.close()
