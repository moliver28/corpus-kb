"""Adversarial stress on the DuckDB FTS index lifecycle (Lane S, TEST-ONLY).

Hermetic: migrated tmp ``.duckdb`` file, no Ollama, no Postgres. The
``ensure_fts_index`` count-watermark contract is pushed at its edges: an
index missing entirely, an index dropped while the watermark still looks
current, a rebuild run twice in a row, and two ensure calls racing through
``asyncio.gather`` (both on a fresh index and across a watermark drift).
Every path must end with an index that actually serves ``match_bm25``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_fts import ensure_fts_index, rebuild_fts_index
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway

pytestmark = pytest.mark.asyncio

TENANT1 = "a0000000-0000-0000-0000-000000000001"
DOC1 = "d0000000-0000-0000-0000-000000000001"


@pytest.fixture
async def gw(tmp_path: Path) -> DuckDbGateway:
    db = tmp_path / "fts-stress.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, 'a.md', 'text', 'h')",
        DOC1,
        TENANT1,
    )
    try:
        yield gateway
    finally:
        await gateway.close()


async def _add_chunk(gateway: DuckDbGateway, index: int, text: str) -> None:
    await gateway.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " VALUES (?, ?, ?, ?, ?)",
        f"c0000000-0000-0000-0000-00000000000{index}",
        TENANT1,
        DOC1,
        index,
        text,
    )


async def _lexical_hits(gateway: DuckDbGateway, term: str) -> list[str]:
    rows = await gateway.fetch(
        "SELECT scored.chunk_id FROM ("
        " SELECT chunks.chunk_id, fts_main_chunks.match_bm25(chunks.chunk_id, ?) AS score"
        " FROM chunks) scored WHERE scored.score IS NOT NULL ORDER BY 1",
        term,
    )
    return [str(row["chunk_id"]) for row in rows]


async def test_index_missing_rebuilds_and_serves(gw: DuckDbGateway) -> None:
    await _add_chunk(gw, 1, "needle token")
    assert await ensure_fts_index(gw) is True
    assert await _lexical_hits(gw, "needle") == ["c0000000-0000-0000-0000-000000000001"]


async def test_dropped_index_while_watermark_current_rebuilds(gw: DuckDbGateway) -> None:
    """The dropped index cannot lie through the watermark: it always rebuilds."""
    await _add_chunk(gw, 1, "needle token")
    assert await ensure_fts_index(gw) is True
    await gw.execute("PRAGMA drop_fts_index('main.chunks')")
    assert await ensure_fts_index(gw) is True
    assert await _lexical_hits(gw, "needle") == ["c0000000-0000-0000-0000-000000000001"]


async def test_rebuild_twice_in_a_row_stays_consistent(gw: DuckDbGateway) -> None:
    """A fresh index answers False twice; a forced rebuild twice still serves."""
    await _add_chunk(gw, 1, "needle token")
    assert await ensure_fts_index(gw) is True
    assert await ensure_fts_index(gw) is False
    assert await ensure_fts_index(gw) is False
    await gw.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " VALUES (?, ?, ?, 2, 'zzneedle second')",
        "c0000000-0000-0000-0000-000000000002",
        TENANT1,
        DOC1,
    )
    assert await ensure_fts_index(gw) is True  # drift rebuild right after a no-op
    assert sorted(await _lexical_hits(gw, "needle")) == ["c0000000-0000-0000-0000-000000000001"]
    assert sorted(await _lexical_hits(gw, "zzneedle")) == ["c0000000-0000-0000-0000-000000000002"]


async def test_two_ensure_calls_race_on_a_current_index(gw: DuckDbGateway) -> None:
    """Racing ensures on a current index agree: no rebuild, no corruption."""
    import asyncio

    await _add_chunk(gw, 1, "needle token")
    assert await ensure_fts_index(gw) is True
    outcomes = await asyncio.gather(ensure_fts_index(gw), ensure_fts_index(gw))
    assert outcomes == [False, False]
    assert await _lexical_hits(gw, "needle") == ["c0000000-0000-0000-0000-000000000001"]


# FINDING 4 (fixed): a concurrent create race converges without an exception
async def test_two_ensure_calls_race_across_drift(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Racing ensures on a stale index both rebuild; the index stays whole.

    Deterministic interleave: a slow double for the rebuild blocks until
    BOTH ensure calls have passed their watermark check, so both take the
    rebuild path (no wall-clock race decides who sees the drift).
    """
    import asyncio

    from corpus_kb.storage import duckdb_fts

    await _add_chunk(gw, 1, "needle token")
    assert await ensure_fts_index(gw) is True
    await _add_chunk(gw, 2, "second zzneedle token")

    real_rebuild = duckdb_fts.rebuild_fts_index
    arrivals: list[int] = []
    release = asyncio.Event()

    async def slow_rebuild(_gateway: Any = None) -> None:
        arrivals.append(1)
        if len(arrivals) == 2:
            release.set()
        await release.wait()
        await real_rebuild(gw)

    monkeypatch.setattr(duckdb_fts, "rebuild_fts_index", slow_rebuild)
    outcomes = await asyncio.gather(ensure_fts_index(gw), ensure_fts_index(gw))
    monkeypatch.undo()

    assert outcomes == [True, True]
    assert sorted(await _lexical_hits(gw, "zzneedle")) == ["c0000000-0000-0000-0000-000000000002"]
    assert sorted(await _lexical_hits(gw, "needle")) == ["c0000000-0000-0000-0000-000000000001"]


async def test_rebuild_create_race_loser_keeps_winner_results(gw: DuckDbGateway) -> None:
    """The CREATE loser verifies the winning index; results match pre-race."""
    import asyncio

    await _add_chunk(gw, 1, "needle token")
    await _add_chunk(gw, 2, "second zzneedle token")
    assert await ensure_fts_index(gw) is True
    before = {term: await _lexical_hits(gw, term) for term in ("needle", "zzneedle")}

    class _RaceGateway:
        """Hold the first CREATE until the second CREATE wins the index."""

        def __init__(self, inner: DuckDbGateway) -> None:
            self.inner = inner
            self.creates = 0
            self.winner_created = asyncio.Event()

        async def execute(self, sql: str, *args: Any) -> str:
            if "create_fts_index" not in sql:
                return await self.inner.execute(sql, *args)
            self.creates += 1
            if self.creates == 1:
                await self.winner_created.wait()
            result = await self.inner.execute(sql, *args)
            if self.creates == 2:
                self.winner_created.set()
            return result

        async def fetchval(self, sql: str, *args: Any) -> Any:
            return await self.inner.fetchval(sql, *args)

    raced = _RaceGateway(gw)
    await asyncio.gather(rebuild_fts_index(raced), rebuild_fts_index(raced))
    assert raced.creates == 2
    after = {term: await _lexical_hits(gw, term) for term in ("needle", "zzneedle")}
    assert after == before


async def test_unrelated_create_catalog_error_still_raises() -> None:
    """Only the 'already exists' CatalogException is absorbed."""
    import duckdb

    class _BrokenGateway:
        def __init__(self) -> None:
            self.fetch_calls: list[str] = []

        async def execute(self, sql: str, *args: Any) -> str:
            if "create_fts_index" in sql:
                raise duckdb.CatalogException("Catalog Error: table main.chunks is locked")
            return "OK"

        async def fetchval(self, sql: str, *args: Any) -> Any:
            self.fetch_calls.append(sql)
            return 0

    broken = _BrokenGateway()
    with pytest.raises(duckdb.CatalogException, match="is locked"):
        await rebuild_fts_index(broken)
    assert broken.fetch_calls == []


async def test_already_exists_probe_rejects_stale_docs_count() -> None:
    """A surviving index whose docs count disagrees with chunks fails the probe."""
    import duckdb

    class _StaleGateway:
        async def execute(self, sql: str, *args: Any) -> str:
            if "create_fts_index" in sql:
                raise duckdb.CatalogException("FTS index already exists on main.chunks")
            return "OK"

        async def fetchval(self, sql: str, *args: Any) -> Any:
            return 2 if "FROM chunks" in sql and "match_bm25" not in sql else 1

    with pytest.raises(RuntimeError, match="docs"):
        await rebuild_fts_index(_StaleGateway())


async def test_zero_chunks_rebuild_is_a_no_op_cycle(gw: DuckDbGateway) -> None:
    """An empty table rebuilds once, then stays quiet across re-checks."""
    assert await ensure_fts_index(gw) is True
    for _ in range(3):
        assert await ensure_fts_index(gw) is False
