"""The synthetic vector-matrix seed, shared by the two bench scripts.

Moved verbatim out of ``_bench_latency_paths.matrix_sample`` (perf-program
W0-a) so ``bench_ops.py`` can seed the same shape for the screen
stage-split probe without cloning the insert SQL. Pure seeding: no
timing, no gating — the callers own the measurement.
"""

from __future__ import annotations

import uuid
from typing import Any

import numpy as np

from corpus_kb.storage.duckdb_support import vector_literal


async def seed_matrix(
    store: Any, tenant: str, docs: int, dims: int, seed: int
) -> tuple[str, list[str]]:
    """Seed one documents row, ``docs`` chunks, and their FLOAT[dims] vectors.

    Returns ``(doc_id, chunk_ids)``. The vectors come from one seeded
    ``default_rng`` draw, so every caller sees byte-identical data for
    the same (docs, dims, seed).
    """
    vectors = np.random.default_rng(seed).standard_normal((docs, dims))
    doc_id = str(uuid.uuid4())
    await store.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, chunk_count) "
        "VALUES (?, ?, ?, 'text', ?)",
        doc_id,
        tenant,
        f"bench-matrix/{tenant}",
        docs,
    )
    chunk_ids = [str(uuid.uuid4()) for _ in range(docs)]
    chunk_rows = [
        (chunk_ids[i], tenant, doc_id, i, f"bench chunk {i} of the synthetic matrix store.")
        for i in range(docs)
    ]
    await store.executemany(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text) "
        "VALUES (?, ?, ?, ?, ?)",
        chunk_rows,
    )
    vector_rows = [
        (chunk_ids[i], tenant, vector_literal(vectors[i].tolist())) for i in range(docs)
    ]
    await store.executemany(
        f"INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding) "
        f"VALUES (?, ?, CAST(? AS FLOAT[{dims}]))",
        vector_rows,
    )
    return doc_id, chunk_ids
