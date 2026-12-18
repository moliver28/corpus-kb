"""The chunks_vectors write body for EmbedChunksProjection (Wave 2b split).

One module so ``embed_projection.py`` keeps its ``max_file_lines`` ceiling.
Both engine arms live here: Postgres keeps the byte-identical per-row
INSERT (the ``$3::halfvec`` literal form); DuckDB lands the whole batch as
ONE Arrow-table INSERT — vectors ride ``fixed_size_list<float32>[2560]``
columns straight into ``FLOAT[2560]``, so no string literal and no
per-row bind (the bind law costs ~0.8 ms a value; the Arrow insert of the
same rows is about 330x faster, design spike).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS
from corpus_kb.projections.ids import deterministic_chunk_id
from corpus_kb.rag.vector_check import is_usable_vector
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.gateway import SqlGateway

INSERT_SQL_TEMPLATE = """
                            INSERT INTO chunks_vectors
                            (chunk_id, tenant_id, embedding, embedding_model, degraded)
                            VALUES ($1, $2, {vector_cast}, $4, $5)
                            ON CONFLICT (chunk_id) DO UPDATE SET
                                embedding = {vector_cast},
                                embedding_model = $4,
                                degraded = $5,
                                embedded_at = NOW()
                            """

_ARROW_CONFLICT_SQL = (
    "ON CONFLICT (chunk_id) DO UPDATE SET embedding = excluded.embedding,"
    " embedding_model = excluded.embedding_model, degraded = excluded.degraded,"
    " embedded_at = NOW()"
)


async def insert_chunk_vectors(
    tx: SqlGateway,
    tenant_id: UUID,
    doc_uuid: UUID,
    batch_start: int,
    vectors: list[list[float]],
    model: str,
    vector_cast: str,
    vector_arg: Any,
) -> None:
    """Write one embedded batch; DuckDB batches, Postgres loops verbatim.

    ``vector_cast``/``vector_arg`` are the projection's per-backend vector
    bind pieces (the halfvec text form and its builder, Postgres only).
    """
    if isinstance(tx, DuckDbGateway):
        rows = [
            {
                "chunk_id": str(deterministic_chunk_id(doc_uuid, batch_start + j)),
                "tenant_id": str(tenant_id),
                "embedding": vector,
                "embedding_model": model,
                "degraded": not is_usable_vector(vector, EMBEDDING_DIMENSIONS),
            }
            for j, vector in enumerate(vectors)
        ]
        # The write-side arena first (Wave 1c): usable vectors land in the
        # delta in microseconds, then the table write runs below. The sink
        # never raises; a skipped row is the catch-up's repair job.
        from corpus_kb.handlers.arena_write_arm import arena_write_for_vectors

        usable = [
            (str(row["chunk_id"]), vector)
            for row, vector in zip(rows, vectors, strict=True)
            if not row["degraded"]
        ]
        if usable:
            await arena_write_for_vectors(
                tx,
                str(tenant_id),
                model,
                [item[0] for item in usable],
                [item[1] for item in usable],
            )
        await tx.arrow_insert(
            "chunks_vectors",
            rows,
            vector_columns={"embedding": EMBEDDING_DIMENSIONS},
            conflict_sql=_ARROW_CONFLICT_SQL,
        )
        return
    for j, vector in enumerate(vectors):
        chunk_id = deterministic_chunk_id(doc_uuid, batch_start + j)
        await tx.execute(
            INSERT_SQL_TEMPLATE.format(vector_cast=vector_cast),
            str(chunk_id),
            str(tenant_id),
            vector_arg(vector),
            model,
            not is_usable_vector(vector, EMBEDDING_DIMENSIONS),
        )
