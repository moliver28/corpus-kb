"""Live-Postgres legs for the postgres-only retrieval-plane gates.

The settings readers and SQL shapes are pinned offline
(tests/test_sync06_retrieval_plane_keys.py, tests/test_vector_search_ordering.py,
tests/test_search_settings.py); this file runs the gates against the real
pgvector connection so the ON and OFF sides execute, not just parse:

- ``retrieval.hnsw.*``: the SET LOCAL statements run inside a real
  transaction and revert with it (transaction-local, U20);
- ``retrieval.qa_context_in_fts``: the ON expression really matches a
  qa_context question term the OFF expression ignores;
- ``retrieval.vector_index``: forced exact scan (OFF) and the ANN arm
  (ON) agree on the same seeded corpus top hit.

The matryoshka two-tier arm has its own live file
(tests/test_matryoshka_postgres.py).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from corpus_kb.research.search_settings import (
    HnswSettings,
    apply_hnsw_settings,
    load_hnsw_settings,
    set_local_statements,
)

pytestmark = pytest.mark.requires_postgres

TENANT = "c0ffee00-0000-0000-0000-000000000001"


def _one_hot(index: int, dims: int = 2560) -> list[float]:
    vec = [0.0] * dims
    vec[index] = 1.0
    return vec


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


async def _seed(pg_pool: Any, doc_source: str) -> tuple[str, str, str]:
    """Three tenant-scoped rows: doc + two chunks with one-hot halfvecs."""
    doc_id = str(uuid4())
    chunk_near = str(uuid4())
    chunk_far = str(uuid4())
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
            " VALUES ($1, $2, $3, 'text', $4)",
            doc_id,
            TENANT,
            doc_source,
            doc_source,
        )
        for chunk_id, index, text in (
            (chunk_near, 10, "zzyzx near target"),
            (chunk_far, 2500, "unrelated filler"),
        ):
            await conn.execute(
                "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
                " VALUES ($1, $2, $3, $4, $5)",
                chunk_id,
                TENANT,
                doc_id,
                0 if chunk_id == chunk_near else 1,
                text,
            )
            await conn.execute(
                "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model,"
                " embedding, degraded) VALUES ($1, $2, 'stub', $3::halfvec, FALSE)",
                chunk_id,
                TENANT,
                _vector_literal(_one_hot(index)),
            )
    return doc_id, chunk_near, chunk_far


async def _cleanup(pg_pool: Any, doc_id: str) -> None:
    async with pg_pool.acquire() as conn:
        await conn.execute("DELETE FROM chunks_vectors WHERE tenant_id = $1", TENANT)
        await conn.execute("DELETE FROM chunks WHERE tenant_id = $1", TENANT)
        await conn.execute(
            "DELETE FROM documents WHERE tenant_id = $1 AND doc_id = $2", TENANT, doc_id
        )


# ---------------------------------------------------------------------------
# retrieval.hnsw.*: SET LOCAL under a real transaction
# ---------------------------------------------------------------------------


async def test_hnsw_set_local_runs_and_reverts_on_a_real_connection(pg_pool) -> None:
    """The apply side executes on live pgvector; SET LOCAL is txn-scoped.

    Inside the transaction SHOW answers the applied values; after the
    transaction ends they are gone (the session never keeps them).
    """
    version_row = await pg_pool.fetchval(
        "SELECT extversion FROM pg_extension WHERE extname = 'pgvector'"
    )
    from corpus_kb.research.search_settings import parse_pgvector_version, supports_iterative_scan

    if not supports_iterative_scan(version_row):
        pytest.skip(
            f"pgvector {version_row} predates the hnsw scan GUCs "
            f"(needs >= {parse_pgvector_version('0.8.0')}); the apply side is a no-op there"
        )
    settings = load_hnsw_settings(
        {
            "retrieval": {
                "hnsw": {
                    "iterative_scan": "relaxed_order",
                    "ef_search": 123,
                    "max_scan_tuples": 20000,
                }
            }
        }
    )
    async with pg_pool.acquire() as conn:
        before = await conn.fetchval("SHOW hnsw.iterative_scan")
        async with conn.transaction():
            applied = await apply_hnsw_settings(conn, settings)
            assert applied is True
            assert await conn.fetchval("SHOW hnsw.iterative_scan") == "relaxed_order"
            assert int(await conn.fetchval("SHOW hnsw.ef_search")) == 123
            assert int(await conn.fetchval("SHOW hnsw.max_scan_tuples")) == 20000
        after = await conn.fetchval("SHOW hnsw.iterative_scan")
        assert before == after, "SET LOCAL must not leak past the transaction"

    # The OFF posture emits nothing (pre-iterative pgvector compatibility).
    assert set_local_statements(HnswSettings(iterative_scan="off")) == ()


# ---------------------------------------------------------------------------
# retrieval.qa_context_in_fts: the ON expression matches qa_context text
# ---------------------------------------------------------------------------


async def test_qa_context_in_fts_live_predicate(pg_pool) -> None:
    """ON really matches a term that only exists in the question text.

    The predicate runs the exact expression the lexical arm embeds
    (handlers/query_vector_rows.fts_vector_expression) over a real row.
    """
    from corpus_kb.handlers.query_vector_rows import fts_vector_expression

    doc_id, chunk_near, _chunk_far = await _seed(pg_pool, "test-qa-context")
    try:
        async with pg_pool.acquire() as conn:
            await conn.execute(
                "UPDATE chunks SET qa_context = $3::jsonb WHERE chunk_id = $1 AND tenant_id = $2",
                chunk_near,
                TENANT,
                '{"question": "what does the glorb budget cover?"}',
            )
            rare = "glorb"
            on_expr = fts_vector_expression(True)
            off_expr = fts_vector_expression(False)
            on_hit = await conn.fetchval(
                "SELECT count(*) FROM chunks WHERE tenant_id = $1 AND"
                f" {on_expr} @@ plainto_tsquery('english', $2)",
                TENANT,
                rare,
            )
            off_hit = await conn.fetchval(
                "SELECT count(*) FROM chunks WHERE tenant_id = $1 AND"
                f" {off_expr} @@ plainto_tsquery('english', $2)",
                TENANT,
                rare,
            )
            body_hit = await conn.fetchval(
                "SELECT count(*) FROM chunks WHERE tenant_id = $1 AND"
                f" {on_expr} @@ plainto_tsquery('english', $2)",
                TENANT,
                "zzyzx target",
            )
        assert on_hit == 1, "the ON expression must match the question term"
        assert off_hit == 0, "the OFF expression must ignore the question text"
        assert body_hit == 1, "chunk body text stays findable with the flag on"
    finally:
        await _cleanup(pg_pool, doc_id)


# ---------------------------------------------------------------------------
# retrieval.vector_index: forced exact vs the ANN arm agree on live rows
# ---------------------------------------------------------------------------


async def test_vector_index_off_and_on_agree_on_seeded_rows(pg_pool) -> None:
    """Both postures run real SQL on the halfvec column and find the same
    nearest neighbor; the OFF side reports the forced-exact mode."""
    from corpus_kb.handlers.query_vector_ollama_arm import _halfvec_rows

    doc_id, chunk_near, chunk_far = await _seed(pg_pool, "test-vector-index")
    try:
        async with pg_pool.acquire() as conn:
            query_vector = _one_hot(10)
            off_rows, off_reason = await _halfvec_rows(
                conn,
                query_vector,
                TENANT,
                vector_limit=10,
                dynamic_predicates=[],
                degraded_pred="AND cv.degraded = FALSE",
                exact_threshold=0.5,
                vector_index=False,
            )
            on_rows, on_reason = await _halfvec_rows(
                conn,
                query_vector,
                TENANT,
                vector_limit=10,
                dynamic_predicates=[],
                degraded_pred="AND cv.degraded = FALSE",
                exact_threshold=0.5,
                vector_index=True,
            )
        assert off_reason is None and on_reason is None
        assert len(off_rows) == 2 and len(on_rows) == 2
        assert str(off_rows[0]["chunk_id"]) == chunk_near
        assert str(on_rows[0]["chunk_id"]) == chunk_near
        assert chunk_far in {str(r["chunk_id"]) for r in on_rows}
    finally:
        await _cleanup(pg_pool, doc_id)
