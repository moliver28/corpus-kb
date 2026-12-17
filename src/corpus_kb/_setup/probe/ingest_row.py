"""The write-only ingest fixture row of the install probe (Wave 2b split).

Split from ``trials.py`` so both files keep the 250-line soft limit; this
module owns the degraded fixture constants, the seed, the lexical search
row, and the ingest write row. One warm-up pass, then three timed passes
over fresh document ids; each pass writes one synthetic document through
the engine's write seams — Wave 2b: the chunk and vector writes ride the
Arrow batch seam (one INSERT statement each; the bind law made the
per-row forms cost milliseconds a statement).
"""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from corpus_kb._setup.probe.writers import DEGRADED_MS_EDGES, FINE_MS_EDGES, skip, stable_band

#: Fixed fixture identity (D1): deterministic ids, no randomness.
TENANT = "a0000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"

#: Search fixture shape: five chunks, three of them hit the term.
CHUNK_TEXTS = ("quick brown fox", "quick walrus", "quick sloth", "slow ghost", "slow otter")
QUERY = "quick"

#: Ingest fixture shape: the §13 write unit is 8 chunks per document.
INGEST_CHUNKS = 8


async def seed_fixture(gateway: Any) -> None:
    """Insert one document, five chunks, zero vectors marked degraded."""
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        DOC,
        TENANT,
        "probe.md",
        "text",
        "probe-hash",
    )
    chunk_ids = [f"c0000000-0000-0000-0000-{index + 1:012d}" for index in range(len(CHUNK_TEXTS))]
    await gateway.arrow_insert(
        "chunks",
        [
            {
                "chunk_id": cid,
                "tenant_id": TENANT,
                "doc_id": DOC,
                "chunk_index": index,
                "text": text,
            }
            for index, (cid, text) in enumerate(zip(chunk_ids, CHUNK_TEXTS, strict=True))
        ],
    )
    await gateway.arrow_insert(
        "chunks_vectors",
        [
            {
                "chunk_id": cid,
                "tenant_id": TENANT,
                "embedding_model": "none",
                "embedding": [0.0] * 2560,
                "degraded": True,
            }
            for cid in chunk_ids
        ],
        vector_columns={"embedding": 2560},
    )


async def timed_search_row(gateway: Any) -> dict[str, Any]:
    """End-to-end lexical-only RRF search; no embedder, so the vector arm
    abstains and the lexical arm fuses alone."""
    from corpus_kb.domain.models import SearchQuery
    from corpus_kb.handlers.query_handler import QueryHandler

    handler_config: dict[str, Any] = {
        "embedding": {"provider": "ollama"},
        "retrieval": {"exclude_degraded": False},
        "search": {"reranker": "none"},
        "reranking": {"enabled": False},
    }
    handler = QueryHandler(gateway, embedder=None, config=handler_config)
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
    return {
        "warm_ms_band": stable_band(times, DEGRADED_MS_EDGES),
        "top_k": 10,
        "results": len(envelope.results),
        "fixture": "duckdb-scratch-5-chunks",
        "source": "queryhandler-lexical-only",
    }


async def timed_ingest_row(gateway: Any) -> dict[str, Any]:
    """Write-only ingest statements per document; no model, no extraction.

    One warm-up pass, then three timed passes over fresh document ids;
    the median pass is the row.
    """
    zero = [0.0] * 2560
    texts = [f"probe chunk {i} filler text" for i in range(INGEST_CHUNKS)]
    await _ingest_pass(gateway, 0, texts, zero)  # warm-up
    times = []
    for pass_index in range(1, 4):
        started = time.perf_counter()
        statements = await _ingest_pass(gateway, pass_index, texts, zero)
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    per_statement = [t / statements for t in times]
    return {
        "per_doc_ms_band": stable_band(times, DEGRADED_MS_EDGES),
        "per_statement_ms_band": stable_band(per_statement, FINE_MS_EDGES),
        "statements_per_doc": statements,
        "chunks_per_doc": INGEST_CHUNKS,
        "fixture": "documents+chunks+chunks_vectors, zero vectors",
        "source": "gateway-write-statements",
    }


async def _ingest_pass(gateway: Any, pass_index: int, texts: list[str], zero: list[float]) -> int:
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
    chunk_rows = [
        {"chunk_id": cid, "tenant_id": TENANT, "doc_id": doc, "chunk_index": i, "text": t}
        for i, (cid, t) in enumerate(zip(chunk_ids, texts, strict=True))
    ]
    await gateway.arrow_insert(
        "chunks",
        chunk_rows,
        conflict_sql="ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING",
    )
    statements += 1
    await gateway.arrow_insert(
        "chunks_vectors",
        [
            {
                "chunk_id": cid,
                "tenant_id": TENANT,
                "embedding_model": "none",
                "embedding": zero,
                "degraded": True,
            }
            for cid in chunk_ids
        ],
        vector_columns={"embedding": 2560},
        conflict_sql=(
            "ON CONFLICT (chunk_id) DO UPDATE SET embedding = excluded.embedding,"
            " embedding_model = excluded.embedding_model, degraded = excluded.degraded,"
            " embedded_at = NOW()"
        ),
    )
    statements += 1
    return statements
