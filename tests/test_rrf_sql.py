"""Tests for corpus.rrf_fusion (migration 006, tie order from 024) — RRF
fusion in pure SQL.

Live tests run against PG16 on localhost:5432 via the explicit-DSN pattern
from tests/test_migrations.py (service-gated skip when unreachable). They
prove the SQL function (with migration 006's body applied) produces the
same chunk_id ordering and 1e-12-close fused scores versus the verbatim
port of the PRE-REFACTOR handler loop (``_python_rrf_reference``, commit
21ea364). That pair is history: since W3-f no code path calls the SQL
function — the query handler and the research path both fuse with the
in-process port (handlers/query_fusion.py), whose bit-exact identity
against migration 024's live body is pinned by
``test_rrf_fusion_024_matches_the_shipped_port_bit_identically`` below
and (offline, recorded fixture) by tests/test_query_determinism.py.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4, uuid5

import pytest

from corpus_kb.domain.models import SearchQuery
from corpus_kb.handlers.query_handler import QueryHandler
from tests.mock_pg import transaction_cm

if TYPE_CHECKING:
    import asyncpg

# Env-derived base DSN (program rule 20) with a per-process scratch database:
# the module only needs a bare database (migration 006 requires no
# extensions), and the pid suffix keeps concurrent pytest sessions from
# dropping each other's database (issue #327).
import os

import research_db

DB_NAME = f"corpus_kb_rrf_{os.getpid() % 100000}_test"
DSN = f"{research_db.BASE_DSN}/{DB_NAME}"
CONNECT_TIMEOUT = 3
MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "corpus_kb"
    / "migrations"
    / "006_rrf_fusion.sql"
)
SCORE_TOLERANCE = 1e-12


def _python_rrf_reference(
    vector_rows: list[dict[str, Any]],
    fts_rows: list[dict[str, Any]],
    k: int,
    rrf_k: int = 60,
) -> list[tuple[str, str, str, str, float]]:
    """Verbatim port of the pre-refactor Python RRF loop in handle_search.

    Source: git show 21ea364:src/corpus_kb/handlers/query_handler.py, the RRF
    block (lines 97-130). chunk_id/doc_id are uuid strings here. Returns
    (chunk_id, text, source, doc_id, score) tuples in fused order.
    """
    scores: dict[str, float] = {}
    texts: dict[str, str] = {}
    sources: dict[str, str] = {}
    doc_ids: dict[str, str] = {}

    for rank, row in enumerate(vector_rows):
        cid = row["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank + 1)
        texts[cid] = row["text"]
        sources[cid] = row["source"]
        doc_ids[cid] = row["doc_id"]

    for rank, row in enumerate(fts_rows):
        cid = row["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank + 1)
        texts[cid] = row["text"]
        sources[cid] = row["source"]
        doc_ids[cid] = row["doc_id"]

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:k]
    return [(cid, texts[cid], sources[cid], doc_ids[cid], score) for cid, score in ranked]


def _side_rows(prefix: str, n: int, chunk_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Build one synthetic result side: {chunk_id, text, source, doc_id, score}."""
    rows = []
    for i in range(n):
        rows.append(
            {
                "chunk_id": chunk_ids[i] if chunk_ids else str(uuid4()),
                "text": f"{prefix} chunk {i}",
                "source": f"{prefix}_source",
                "doc_id": str(uuid4()),
                "score": 1.0 - i * 0.01,
            }
        )
    return rows


async def _sql_rrf(
    conn: asyncpg.Connection,
    vector_rows: list[dict[str, Any]] | None,
    fts_rows: list[dict[str, Any]] | None,
    k: int,
    rrf_k: int | None = 60,
) -> list[tuple[str, str, str, str, float]]:
    """Call corpus.rrf_fusion. None side => SQL NULL; rrf_k=None => DEFAULT."""
    vector_json = json.dumps(vector_rows) if vector_rows is not None else None
    fts_json = json.dumps(fts_rows) if fts_rows is not None else None
    if rrf_k is None:
        rows = await conn.fetch(
            "SELECT chunk_id::text AS cid, text, source, doc_id::text AS did, score "
            "FROM corpus.rrf_fusion($1::jsonb, $2::jsonb, $3)",
            vector_json,
            fts_json,
            k,
        )
    else:
        rows = await conn.fetch(
            "SELECT chunk_id::text AS cid, text, source, doc_id::text AS did, score "
            "FROM corpus.rrf_fusion($1::jsonb, $2::jsonb, $3, $4)",
            vector_json,
            fts_json,
            k,
            rrf_k,
        )
    return [(r["cid"], r["text"], r["source"], r["did"], r["score"]) for r in rows]


def _assert_identical(
    sql_rows: list[tuple[str, str, str, str, float]],
    py_rows: list[tuple[str, str, str, str, float]],
) -> None:
    """Byte-identical chunk_id ordering, identical metadata, float-equal scores."""
    assert [r[0] for r in sql_rows] == [r[0] for r in py_rows]
    for sql_row, py_row in zip(sql_rows, py_rows, strict=True):
        assert sql_row[1:4] == py_row[1:4]
        assert abs(sql_row[4] - py_row[4]) < SCORE_TOLERANCE


@pytest.fixture(scope="module")
def rrf_scratch_db() -> None:
    """Create the module's bare throwaway database; drop it after.

    Mirrors tests/research_db.py's bootstrap minus the extensions: migration
    006 defines corpus.rrf_fusion with no extension dependencies, so a bare
    database owned by the app role is the whole contract.
    """
    import asyncio

    import asyncpg

    async def _create() -> None:
        admin = await asyncpg.connect(research_db.super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
            await admin.execute(f'CREATE DATABASE "{DB_NAME}" OWNER {research_db._PG_USER}')
        finally:
            await admin.close()
        # Migration 006 creates corpus.rrf_fusion: the bare database needs the
        # corpus schema (the base schema.sql normally creates it).
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("CREATE SCHEMA IF NOT EXISTS corpus")
        finally:
            await conn.close()

    async def _drop() -> None:
        admin = await asyncpg.connect(research_db.super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
        finally:
            await admin.close()

    asyncio.run(_create())
    yield
    asyncio.run(_drop())


@pytest.fixture
async def live_conn(rrf_scratch_db):
    """Explicit-DSN PG16 connection with migration 006 applied (idempotent).

    Reachability is the requires_postgres marker's job (conftest TCP probe);
    the connect itself stays bare.
    """
    import asyncpg

    conn = await asyncio.wait_for(asyncpg.connect(DSN), timeout=CONNECT_TIMEOUT)
    await conn.execute(MIGRATION.read_text(encoding="utf-8"))
    yield conn
    await conn.close()


@pytest.fixture
async def live_conn_024(rrf_scratch_db):
    """Same server with migration 024's body applied (idempotent).

    The 006-fixture tests re-apply 006 on setup, so each test always sees
    the body it names — CREATE OR REPLACE makes the flips clean.
    """
    import asyncpg

    conn = await asyncio.wait_for(asyncpg.connect(DSN), timeout=CONNECT_TIMEOUT)
    migration_024 = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "corpus_kb"
        / "migrations"
        / "024_rrf_fusion_tiebreak.sql"
    )
    await conn.execute(migration_024.read_text(encoding="utf-8"))
    yield conn
    await conn.close()


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_migration_006_double_apply_is_noop(rrf_scratch_db) -> None:
    """CREATE OR REPLACE makes re-applying 006 clean on a live server."""
    import asyncpg

    conn = await asyncio.wait_for(asyncpg.connect(DSN), timeout=CONNECT_TIMEOUT)
    try:
        sql = MIGRATION.read_text(encoding="utf-8")
        await conn.execute(sql)
        # Second apply must be a no-op success, not an error.
        await conn.execute(sql)
        present = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n "
            "ON n.oid = p.pronamespace WHERE n.nspname = 'corpus' "
            "AND p.proname = 'rrf_fusion')"
        )
        assert present
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_matches_python_on_overlapping_sides(live_conn) -> None:
    """Chunks in both sides accumulate both rank contributions; FTS metadata wins."""
    shared = [str(uuid4()) for _ in range(2)]
    vector_rows = _side_rows("vec", 4, chunk_ids=[shared[0], str(uuid4()), shared[1], str(uuid4())])
    fts_rows = _side_rows("fts", 3, chunk_ids=[shared[1], shared[0], str(uuid4())])

    sql_rows = await _sql_rrf(live_conn, vector_rows, fts_rows, k=10)
    py_rows = _python_rrf_reference(vector_rows, fts_rows, k=10)

    _assert_identical(sql_rows, py_rows)
    # shared[0] at vec rank 0 + fts rank 1 (1/61 + 1/62) outranks
    # shared[1] at vec rank 2 + fts rank 0 (1/63 + 1/61).
    assert sql_rows[0][0] == shared[0]
    assert sql_rows[1][0] == shared[1]
    # Python dict-overwrite order means the FTS side's text wins for overlaps.
    assert sql_rows[0][1] == "fts chunk 1"
    assert sql_rows[1][1] == "fts chunk 0"


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_matches_python_on_disjoint_sides(live_conn) -> None:
    """Equal ranks across disjoint sides tie; ties keep Python's stable order."""
    vector_rows = _side_rows("vec", 3)
    fts_rows = _side_rows("fts", 3)

    sql_rows = await _sql_rrf(live_conn, vector_rows, fts_rows, k=10)
    py_rows = _python_rrf_reference(vector_rows, fts_rows, k=10)

    _assert_identical(sql_rows, py_rows)
    expected_order = [
        vector_rows[0]["chunk_id"],
        fts_rows[0]["chunk_id"],
        vector_rows[1]["chunk_id"],
        fts_rows[1]["chunk_id"],
        vector_rows[2]["chunk_id"],
        fts_rows[2]["chunk_id"],
    ]
    assert [r[0] for r in sql_rows] == expected_order


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_matches_python_with_empty_vector_side(live_conn) -> None:
    """An empty vector side yields the FTS side in rank order."""
    fts_rows = _side_rows("fts", 3)
    sql_rows = await _sql_rrf(live_conn, [], fts_rows, k=10)
    py_rows = _python_rrf_reference([], fts_rows, k=10)
    _assert_identical(sql_rows, py_rows)


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_matches_python_with_empty_fts_side(live_conn) -> None:
    """An empty FTS side yields the vector side in rank order."""
    vector_rows = _side_rows("vec", 3)
    sql_rows = await _sql_rrf(live_conn, vector_rows, [], k=10)
    py_rows = _python_rrf_reference(vector_rows, [], k=10)
    _assert_identical(sql_rows, py_rows)


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_null_side_behaves_like_empty(live_conn) -> None:
    """A NULL JSONB side contributes nothing, same as an empty array."""
    fts_rows = _side_rows("fts", 2)
    sql_rows = await _sql_rrf(live_conn, None, fts_rows, k=10)
    py_rows = _python_rrf_reference([], fts_rows, k=10)
    _assert_identical(sql_rows, py_rows)


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_single_result(live_conn) -> None:
    """A single hit scores exactly 1/(rrf_k + 1)."""
    vector_rows = _side_rows("vec", 1)
    sql_rows = await _sql_rrf(live_conn, vector_rows, [], k=10)
    py_rows = _python_rrf_reference(vector_rows, [], k=10)
    _assert_identical(sql_rows, py_rows)
    assert len(sql_rows) == 1
    assert abs(sql_rows[0][4] - 1.0 / 61) < SCORE_TOLERANCE


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_both_sides_empty_returns_no_rows(live_conn) -> None:
    """Two empty sides fuse to an empty result, like the Python loop."""
    assert await _sql_rrf(live_conn, [], [], k=10) == []
    assert _python_rrf_reference([], [], k=10) == []


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_default_rrf_k_is_60(live_conn) -> None:
    """Omitting rrf_k uses the DEFAULT 60, matching the old Python constant."""
    vector_rows = _side_rows("vec", 2)
    fts_rows = _side_rows("fts", 2)
    sql_rows = await _sql_rrf(live_conn, vector_rows, fts_rows, k=10, rrf_k=None)
    py_rows = _python_rrf_reference(vector_rows, fts_rows, k=10, rrf_k=60)
    _assert_identical(sql_rows, py_rows)


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_custom_rrf_k(live_conn) -> None:
    """A non-default rrf_k flows through to the same formula on both sides."""
    vector_rows = _side_rows("vec", 3)
    fts_rows = _side_rows("fts", 3)
    sql_rows = await _sql_rrf(live_conn, vector_rows, fts_rows, k=10, rrf_k=10)
    py_rows = _python_rrf_reference(vector_rows, fts_rows, k=10, rrf_k=10)
    _assert_identical(sql_rows, py_rows)


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_respects_k_limit(live_conn) -> None:
    """LIMIT k trims the fused list exactly like the Python slice [:k]."""
    vector_rows = _side_rows("vec", 3)
    fts_rows = _side_rows("fts", 3)
    sql_rows = await _sql_rrf(live_conn, vector_rows, fts_rows, k=2)
    py_rows = _python_rrf_reference(vector_rows, fts_rows, k=2)
    _assert_identical(sql_rows, py_rows)
    assert len(sql_rows) == 2


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_rrf_fusion_024_matches_the_shipped_port_bit_identically(live_conn_024) -> None:
    """The STRONGER W3-f pin: the SHIPPED port (handlers/query_fusion.rrf_fuse)
    versus corpus.rrf_fusion with migration 024's body installed — EXACT
    equality, no tolerance: same row order, identical strings, and scores
    bit-equal via IEEE-754 bytes. The 006-fixture tests above pin the
    historical SQL(006) == pre-refactor-loop pair; this one pins the pair
    W3-f actually ships."""
    import struct

    from corpus_kb.handlers.query_fusion import rrf_fuse

    namespace = uuid5(uuid5(UUID("6f6f6f6f-6f6f-6f6f-6f6f-6f6f6f6f6f6f"), "ns"), "w3f-pin")

    def _cid(name: str) -> str:
        return str(uuid5(namespace, name))

    def _row(name: str, score: float, source: str) -> dict[str, Any]:
        return {
            "chunk_id": _cid(name),
            "text": f"w3f 024 pin row {name}",
            "source": source,
            "doc_id": _cid("doc"),
            "score": score,
        }

    vector_rows = [_row("v0", 0.9, "vec"), _row("v1", 0.4, "vec"), _row("t2", 0.1, "vec")]
    fts_rows = [_row("f0", 0.7, "fts"), _row("v0", 0.3, "fts"), _row("t1", 0.2, "fts")]

    sql_rows = await _sql_rrf(live_conn_024, vector_rows, fts_rows, k=10)
    port = rrf_fuse(fts_rows, vector_rows, k=10, rrf_k=60)

    assert [r.chunk_id for r in port] == [UUID(r[0]) for r in sql_rows]
    for fused, sql_row in zip(port, sql_rows, strict=True):
        assert fused.text == sql_row[1]
        assert fused.source == sql_row[2]
        assert str(fused.doc_id) == sql_row[3]
        assert struct.pack(">d", fused.score) == struct.pack(">d", sql_row[4])


@pytest.mark.asyncio
async def test_handle_search_fuses_in_python_without_fusion_sql() -> None:
    """handle_search fuses via handlers.query_fusion.rrf_fuse — the exact
    Python port of this migration. No corpus.rrf_fusion SQL is issued on
    the handler path, and a lexical-only rank-1 hit comes out with the RRF
    score 1/(60 + 1)."""
    cid, did = uuid4(), uuid4()
    fts_row = {
        "chunk_id": cid,
        "text": "fts hit",
        "doc_id": did,
        "source": "s1",
        "score": 0.5,
    }
    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock()
    mock_conn.transaction = MagicMock(return_value=transaction_cm())
    mock_conn.fetch = AsyncMock(side_effect=[[fts_row]])  # FTS arm: the only fetch

    mock_pool = MagicMock()
    mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

    handler = QueryHandler(
        pool=mock_pool,
        config={"embedding": {"provider": "ollama", "model": "nomic-embed-text"}},
    )  # no embedder -> vector side empty
    results = await handler.handle_search(SearchQuery(query="test", k=5))

    issued = [call.args[0] for call in mock_conn.fetch.call_args_list]
    assert issued, "the lexical arm must still run"
    assert all("corpus.rrf_fusion" not in sql for sql in issued)
    assert len(results) == 1
    assert results[0].chunk_id == cid
    assert results[0].doc_id == did
    assert results[0].score == pytest.approx(1.0 / 61)
    assert results[0].text == "fts hit"  # the lexical side wins the metadata
