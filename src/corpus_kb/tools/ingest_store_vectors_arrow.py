"""Vector row builders + the DuckDB Arrow vector write lane (Wave 2b).

Split from ``ingest_store_chunks`` so that file stays under the 250-line
soft limit. ``vector_row`` keeps the literal-bind ``params`` tuple for the
Postgres INSERT; the raw float lists ride along (``embedding_raw`` /
``v1024_raw``) for the DuckDB Arrow insert, which stores them as Arrow
``fixed_size_list<float32>[k]`` columns straight into ``FLOAT[k]`` — no
string literal, no per-row bind (the bind law costs ~0.8 ms a value).
"""

from __future__ import annotations

from typing import NamedTuple

from corpus_kb.tools.ingest_sql import vector_write_params
from corpus_kb.utils.models import Chunk

#: The DuckDB ``chunks_vectors`` upsert identity (matches the parameter
#: form in ``ingest_sql._VECTOR_INSERT``: overwrite, never COALESCE).
VECTOR_ARROW_CONFLICT_SQL = (
    "ON CONFLICT (chunk_id) DO UPDATE SET embedding = excluded.embedding,"
    " vector_1024 = excluded.vector_1024,"
    " embedding_model = excluded.embedding_model,"
    " dimensions = excluded.dimensions, embedded_at = NOW(),"
    " degraded = excluded.degraded"
)

#: The degraded mirror as one Arrow-table UPDATE (the ``executemany`` of
#: ``_CHUNK_DEGRADED_SQL`` paid the bind law per chunk row).
CHUNK_DEGRADED_ARROW_SQL = (
    "UPDATE chunks SET degraded = v.degraded FROM {view} v"
    " WHERE chunks.chunk_id = v.chunk_id AND chunks.tenant_id = v.tenant_id"
)


class VectorRow(NamedTuple):
    """One chunk's vector bind row plus the inputs the write path needs.

    The raw float lists ride along for the DuckDB Arrow lane (Wave 2b);
    ``params`` keeps the literal binds for the Postgres INSERT.
    """

    params: tuple[object, ...]
    degraded: bool
    chunk_id: str
    embedding_model: str
    dimensions: int
    embedding_raw: list[float] | None = None
    v1024_raw: list[float] | None = None


def vector_row(
    tenant_id: str,
    chunk: Chunk,
    embedding_model: str,
    dimensions: int,
    vectors_1024: dict[str, list[float]],
) -> VectorRow:
    """One chunk's vector bind row: (params, degraded flag) + raw vectors."""
    v1024 = vectors_1024.get(str(chunk.chunk_id))
    degraded = all(v == 0.0 for v in chunk.embedding) if chunk.embedding else True
    assert chunk.embedding is not None
    embedding_param, v1024_param = vector_write_params(chunk.embedding, v1024)
    params = (
        chunk.chunk_id,
        tenant_id,
        embedding_param,
        v1024_param,
        embedding_model,
        dimensions,
        degraded,
    )
    return VectorRow(
        params,
        degraded,
        chunk.chunk_id,
        embedding_model,
        dimensions,
        chunk.embedding,
        v1024,
    )


def arrow_vector_rows(tenant_id: str, rows: list[VectorRow]) -> list[dict[str, object]]:
    """The Arrow batch rows for one document's vectors (chunks_vectors).

    Column names match ``ingest_sql._VECTOR_INSERT``: (chunk_id, tenant_id,
    embedding, vector_1024, embedding_model, dimensions, degraded).
    """
    return [
        {
            "chunk_id": row.chunk_id,
            "tenant_id": tenant_id,
            "embedding": row.embedding_raw,
            "vector_1024": row.v1024_raw,
            "embedding_model": row.embedding_model,
            "dimensions": row.dimensions,
            "degraded": row.degraded,
        }
        for row in rows
    ]
