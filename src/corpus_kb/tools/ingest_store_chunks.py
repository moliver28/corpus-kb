"""Module functions for the chunk and vector write paths (W4-1 split).

The vector write and the vector bind-row builder moved here verbatim from
``PostgresIngestStore`` so that file stays under the 250-line soft limit.
The store methods build their rows and delegate here; the ChunkSink seam
keeps its byte-identical shapes. The DuckDB chunk write orchestrates the
two-scope FK dance here and rides the batch statements in
``ingest_store_chunks_batch`` (perf-program W3-a).
"""

from __future__ import annotations

import json
from typing import Any

from corpus_kb.dimensions import RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.errors import ConfigError
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.gateway import SqlGateway, gateway_backend
from corpus_kb.utils.models import Chunk

from . import ingest_batch
from .ingest_sql import (
    IngestSql,
    duckdb_vector_width_probe,
    ingest_sql_for,
    pg_vector_type_mod_probe,
    vector_width_config_error,
)
from .ingest_store_chunks_batch import (
    CHUNK_INSERT_CASTS,
    CHUNK_INSERT_COLUMNS,
    CHUNK_INSERT_CONFLICT_SQL,
    chunk_insert_rows,
    effective_chunk_indexes,
    probe_chunk_state,
    rewrite_chunk_row,
    update_chunks_values,
)
from .ingest_store_vectors_arrow import (
    CHUNK_DEGRADED_ARROW_SQL,
    VECTOR_ARROW_CONFLICT_SQL,
    VectorRow,
    arrow_vector_rows,
)

_CHUNK_TOMBSTONE_SQL = (
    "UPDATE chunks SET tombstoned_at = NOW() WHERE tenant_id = $1 AND doc_id = $2 "
    "AND chunk_index >= $3 AND tombstoned_at IS NULL"
)

# DuckDB: a chunks row referenced by ANY child row (vectors, relations,
# topics, labels, predictions) cannot be rewritten (an UPDATE rewrites the
# row), so a changed or tombstoned chunk's dependents go first. Every one of
# these child rows is derived/replaceable per the migrations that add them.
_DUCKDB_DEPENDENT_TABLES = (
    "chunks_vectors",
    "relations",
    "chunk_topics",
    "chunk_labels",
    "chunk_predictions",
)


async def _probe_vector_width(
    sql: IngestSql, tx: SqlGateway, dimensions: int, embedding_model: str
) -> None:
    if sql.is_duckdb:
        await duckdb_vector_width_probe(tx, dimensions, embedding_model)
    else:
        await pg_vector_type_mod_probe(tx, dimensions, embedding_model)


async def store_vectors(gateway: SqlGateway, tenant_id: str, rows: list[VectorRow]) -> int:
    """Insert prepared vector rows. vectors_1024 rides inside each row.

    Re-embed OVERWRITES: ``vector_1024`` is replaced, never COALESCEd with
    the stored slice, so a re-embed cannot leave a stale matryoshka slice
    next to a fresh vector. Each write also states the row's ``degraded``
    flag honestly (all-zero vectors are the embedder-failure marker) and
    mirrors it onto the owning chunks row.

    Width guard: the embedding column is probed ONCE up front (Postgres
    catalog typmod, DuckDB ``PRAGMA table_info``) and any width error
    inside the loop is re-raised as the same typed ConfigError — a
    model/dimension mismatch is a config problem, not a write failure.

    Wave 2b (DuckDB): the rows land as ONE Arrow-table INSERT, the
    degraded mirror as one Arrow-table UPDATE — the ``executemany`` forms
    paid the ~0.8 ms-a-value bind law per row.
    """
    sql = ingest_sql_for(gateway_backend(gateway))
    params = [row.params for row in rows]
    degraded_flags = [row.degraded for row in rows]
    # The write-side arena first (Wave 1c): the delta lands the usable
    # rows before the table write. The sink never raises; the catch-up
    # repairs any row it skipped.
    if sql.is_duckdb and rows:
        from corpus_kb.handlers.arena_write_arm import arena_write_for_rows

        await arena_write_for_rows(gateway, tenant_id, rows)
    async with gateway.transaction(tenant_id) as tx:
        if rows:
            await _probe_vector_width(sql, tx, rows[0].dimensions, rows[0].embedding_model)
        try:
            if params and sql.is_duckdb:
                duck_tx = _as_duck_tx(tx)
                await duck_tx.arrow_insert(
                    "chunks_vectors",
                    arrow_vector_rows(tenant_id, rows),
                    vector_columns={
                        "embedding": rows[0].dimensions,
                        "vector_1024": RESEARCH_EMBEDDING_DIMENSIONS,
                    },
                    conflict_sql=VECTOR_ARROW_CONFLICT_SQL,
                )
                await duck_tx.arrow_update(
                    CHUNK_DEGRADED_ARROW_SQL,
                    "chunks",
                    [
                        {"chunk_id": row.chunk_id, "tenant_id": tenant_id, "degraded": degraded}
                        for row, degraded in zip(rows, degraded_flags, strict=False)
                    ],
                )
            elif params:
                await tx.executemany(sql.vector_insert_sql, params)
                await ingest_batch.mirror_degraded(
                    tx, [row.chunk_id for row in rows], degraded_flags
                )
        except ConfigError:
            raise
        except Exception as exc:
            raise vector_width_config_error(exc, rows[0].embedding_model) from exc
    return len(rows)


def _as_duck_tx(tx: SqlGateway) -> DuckDbGateway:
    """Narrow a tx-scope gateway to the DuckDB driver (arrow methods)."""
    if not isinstance(tx, DuckDbGateway):
        raise TypeError("The DuckDB vector lane needs the DuckDB gateway")
    return tx


async def _delete_chunk_dependents(tx: SqlGateway, where: str, *args: Any) -> None:
    """Drop a chunk's derived child rows (DuckDB pre-rewrite step)."""
    for table in _DUCKDB_DEPENDENT_TABLES:
        await tx.execute(f"DELETE FROM {table} {where}", *args)


async def store_chunks_duckdb(gateway: SqlGateway, tenant_id: str, chunks: list[Chunk]) -> set[str]:
    """DuckDB chunk write: FK commit-visibility pre-pass, then a batched rewrite.

    Scope 1 (the FK wall, unchanged): a chunk whose stored hash differs
    loses its derived child rows first, and the whole scope commits
    before anything rewrites the chunks rows — DuckDB cannot UPDATE a row
    a child row still references. Scope 2 probes the committed state once
    per document, inserts new chunks in one Arrow-table statement (Wave
    2b), rewrites changed chunks in one set-based Arrow UPDATE, and
    tombstones the shrunken tail.
    """
    needs_embedding: set[str] = set()
    doc_id = chunks[0].document_id
    indexes = effective_chunk_indexes(chunks)
    async with gateway.transaction(tenant_id) as tx:
        state = await probe_chunk_state(tx, tenant_id, chunks, indexes)
        for chunk, chunk_index in zip(chunks, indexes, strict=True):
            stored = state.get((chunk.document_id, chunk_index))
            if stored is not None and stored[1] != chunk.chunk_hash:
                await _delete_chunk_dependents(tx, "WHERE chunk_id = $1", stored[0])
        await _delete_chunk_dependents(
            tx,
            "WHERE tenant_id = $1 AND chunk_id IN (SELECT chunk_id FROM chunks "
            "WHERE tenant_id = $1 AND doc_id = $2 AND chunk_index >= $3)",
            tenant_id,
            doc_id,
            len(chunks),
        )
    async with gateway.transaction(tenant_id) as tx:
        state = await probe_chunk_state(tx, tenant_id, chunks, indexes)
        new_chunks: list[Chunk] = []
        new_indexes: list[int] = []
        update_rows: list[tuple[object, ...]] = []
        repeats: list[tuple[Chunk, int]] = []
        seen: set[tuple[str, int]] = set()
        for chunk, chunk_index in zip(chunks, indexes, strict=True):
            key = (chunk.document_id, chunk_index)
            if key in seen:
                repeats.append((chunk, chunk_index))
                continue
            seen.add(key)
            existing = state.get(key)
            if existing is None:
                # The probe proved the row absent, so the insert lands and
                # the in-memory chunk_id IS the stored id (the per-row
                # RETURNING answered with the same value).
                new_chunks.append(chunk)
                new_indexes.append(chunk_index)
                needs_embedding.add(str(chunk.chunk_id))
            elif existing[1] != chunk.chunk_hash:
                update_rows.append(
                    (
                        chunk.text,
                        chunk.chunk_hash,
                        chunk.source_timestamp,
                        chunk.context_blurb,
                        json.dumps(chunk.metadata),
                        existing[0],
                    )
                )
                chunk.chunk_id = existing[0]
                needs_embedding.add(existing[0])
            else:
                # Hash unchanged, no-op. DuckDB: relations built later in
                # this run carry the in-memory chunk_id, so it is
                # re-pointed at the stored row (extractors key
                # relations on chunk.chunk_id).
                chunk.chunk_id = existing[0]
        if new_chunks:
            # Wave 2b: one Arrow-table INSERT for the new chunk rows (the
            # executemany form paid the ~0.8 ms-a-value bind law per row).
            duck_tx = _as_duck_tx(tx)
            await duck_tx.arrow_insert(
                "chunks",
                [
                    dict(zip(CHUNK_INSERT_COLUMNS, row, strict=True))
                    for row in chunk_insert_rows(tenant_id, new_chunks, new_indexes)
                ],
                casts=CHUNK_INSERT_CASTS,
                conflict_sql=CHUNK_INSERT_CONFLICT_SQL,
            )
        await update_chunks_values(_as_duck_tx(tx), update_rows)
        for chunk, chunk_index in repeats:
            await rewrite_chunk_row(tx, tenant_id, chunk, chunk_index, needs_embedding)
        await tx.execute(
            _CHUNK_TOMBSTONE_SQL,
            tenant_id,
            chunks[0].document_id if chunks else None,
            len(chunks),
        )
    return needs_embedding
