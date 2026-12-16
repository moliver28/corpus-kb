"""Query-bind trial and the degraded rows of the install probe.

The bind trial repeats design §12.3: bound-value, 2560-float list, and
text-literal costs. The degraded rows measure the machine, not the
model service: lexical-only RRF search and write-only ingest statements
against a fixture DuckDB in the caller's scratch directory, deleted
after the run and never committed.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from corpus_kb._setup.probe.writers import (
    DEGRADED_MS_EDGES,
    FINE_MS_EDGES,
    quantize_band,
    skip,
)

#: Fixed fixture identity (D1): deterministic ids, no randomness.
TENANT = "a0000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"

#: Search fixture shape: five chunks, three of them hit the term.
CHUNK_TEXTS = (
    "quick brown fox",
    "quick walrus",
    "quick sloth",
    "slow ghost",
    "slow otter",
)
QUERY = "quick"

#: Ingest fixture shape: the §13 write unit is 8 chunks per document.
INGEST_CHUNKS = 8

#: Hermetic handler config, same shape as the DuckDB search tests.
_HANDLER_CONFIG: dict[str, Any] = {
    "embedding": {"provider": "ollama"},
    "retrieval": {"exclude_degraded": False},
    "search": {"reranker": "none"},
    "reranking": {"enabled": False},
}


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

    no_param = _median_ms(lambda: con.execute("SELECT 1"))
    sql16 = "SELECT " + ", ".join(["?"] * 16)
    sixteen = _median_ms(lambda: con.execute(sql16, [1] * 16))
    per_value = (sixteen - no_param) / 16.0
    list_ms = _median_ms(lambda: con.execute("SELECT ?", [vector]), repeats=5)
    text_ms = _median_ms(lambda: con.execute("SELECT ?", [text]), repeats=5)
    con.close()
    return {
        "per_value_ms_band": quantize_band(per_value, FINE_MS_EDGES),
        "list_2560_ms_band": quantize_band(list_ms, FINE_MS_EDGES),
        "text_vector_2560_ms_band": quantize_band(text_ms, FINE_MS_EDGES),
        "duckdb_sql": "SELECT with 0, 1 and 16 bound values; one 2560-float list; one text literal",
        "source": "duckdb-in-memory",
    }


def _median_ms(call: Any, repeats: int = 15) -> float:
    """Median wall time of ``repeats`` calls, in milliseconds."""
    times = []
    for _ in range(repeats):
        started = time.perf_counter()
        call()
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    return times[len(times) // 2]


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

    db = out_dir / "probe_degraded.duckdb"
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    from corpus_kb.storage.gateway import DuckDbGateway

    gateway = await DuckDbGateway.connect(str(db))
    try:
        await _seed_fixture(gateway)
        search_row = await _timed_search_row(gateway)
        ingest_row = await _timed_ingest_row(gateway)
    finally:
        await gateway.close()
    db.unlink(missing_ok=True)
    return {"search_lexical_rrf": search_row, "ingest_write_only": ingest_row}


async def _seed_fixture(gateway: Any) -> None:
    """Insert one document, five chunks, zero vectors marked degraded."""
    from corpus_kb.storage.duckdb_support import vector_literal

    zero = [0.0] * 2560
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        DOC,
        TENANT,
        "probe.md",
        "text",
        "probe-hash",
    )
    for index, text in enumerate(CHUNK_TEXTS):
        chunk_id = f"c0000000-0000-0000-0000-{index + 1:012d}"
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            chunk_id,
            TENANT,
            DOC,
            index,
            text,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), ?)",
            chunk_id,
            TENANT,
            "none",
            vector_literal(zero),
            True,
        )


async def _timed_search_row(gateway: Any) -> dict[str, Any]:
    """End-to-end lexical-only RRF search; no embedder, so the vector arm
    abstains and the lexical arm fuses alone."""
    from corpus_kb.domain.models import SearchQuery
    from corpus_kb.handlers.query_handler import QueryHandler

    handler = QueryHandler(gateway, embedder=None, config=dict(_HANDLER_CONFIG))
    query = SearchQuery(query=QUERY, k=10, tenant_id=UUID(TENANT))
    for _ in range(2):  # warm the statement cache and the FTS index
        envelope = await handler.handle_search_with_meta(query)
    if not envelope.results:
        return skip("The lexical arm returned no rows on the fixture corpus.")
    times = []
    for _ in range(5):
        started = time.perf_counter()
        envelope = await handler.handle_search_with_meta(query)
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    median = times[len(times) // 2]
    return {
        "warm_ms_band": quantize_band(median, DEGRADED_MS_EDGES),
        "top_k": 10,
        "results": len(envelope.results),
        "fixture": "duckdb-scratch-5-chunks",
        "source": "queryhandler-lexical-only",
    }


async def _timed_ingest_row(gateway: Any) -> dict[str, Any]:
    """Write-only ingest statements per document; no model, no extraction.

    One warm-up pass, then three timed passes over fresh document ids;
    the median pass is the row. Vector writes use the engine's text
    literal route (§12.3: list binds cost seconds).
    """
    zero = "[" + ", ".join("0.000000" for _ in range(2560)) + "]"
    texts = [f"probe chunk {i} filler text" for i in range(INGEST_CHUNKS)]
    await _ingest_pass(gateway, 0, texts, zero)  # warm-up
    times = []
    for pass_index in range(1, 4):
        started = time.perf_counter()
        statements = await _ingest_pass(gateway, pass_index, texts, zero)
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    per_doc = times[len(times) // 2]
    per_statement_ms = per_doc / statements
    return {
        "per_doc_ms_band": quantize_band(per_doc, DEGRADED_MS_EDGES),
        "per_statement_ms_band": quantize_band(per_statement_ms, FINE_MS_EDGES),
        "statements_per_doc": statements,
        "chunks_per_doc": INGEST_CHUNKS,
        "fixture": "documents+chunks+chunks_vectors, zero vectors",
        "source": "gateway-write-statements",
    }


async def _ingest_pass(gateway: Any, pass_index: int, texts: list[str], zero: str) -> int:
    """Write one synthetic document through the engine's write seams."""
    doc = f"d1000000-0000-0000-0000-{pass_index:012d}"
    statements = 0
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        doc,
        TENANT,
        f"probe-{pass_index}.md",
        "text",
        f"probe-hash-{pass_index}",
    )
    statements += 1
    chunk_ids = [f"c1000000-0000-0000-0000-{pass_index:04d}{i:08d}" for i in range(len(texts))]
    rows = [
        {"chunk_id": cid, "tenant_id": TENANT, "doc_id": doc, "chunk_index": i, "text": t}
        for i, (cid, t) in enumerate(zip(chunk_ids, texts, strict=True))
    ]
    await gateway.write_batch("chunks", rows)
    statements += 1
    for cid in chunk_ids:
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), ?)",
            cid,
            TENANT,
            "none",
            zero,
            True,
        )
        statements += 1
    return statements
