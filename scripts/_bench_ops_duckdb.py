"""The DuckDB write-path probe drivers behind bench_ops.py (perf-program W0-a).

Three drivers, one scratch store each: the 32-chunk ``store_chunks_duckdb``
write (new pass + update pass over one timed pair), the ingest store's
entity/relation write (500 + 500 over one timed pair), and the graph
store's batch add (500 + 500 over one timed pair). Timing wraps only the
write calls; seeding and counts stay untimed. None of these paths call
an embedder, so Ollama-down changes nothing here.
"""

from __future__ import annotations

import hashlib
import tempfile
import time
import uuid
from pathlib import Path

from corpus_kb.storage.connect import open_store
from corpus_kb.storage.duckdb_store import DuckDbGraphStore
from corpus_kb.tools.ingest_store import PostgresIngestStore
from corpus_kb.tools.ingest_store_chunks import store_chunks_duckdb
from corpus_kb.utils.models import Chunk, Entity, Relation

from bench_latency import _migrated_scratch  # noqa: E402  (scripts/ sibling)

MS_PER_S = 1000.0
CHUNK_COUNT = 32
ROW_COUNT = 500
# The update pass mutates the last chunk hashes, so the dependent-delete
# pre-pass and the rewrite branch both run inside the timed pair.
UPDATE_MUTATIONS = 4


async def _insert_document(store: object, tenant: str, doc_id: str, chunk_count: int) -> None:
    """One documents row (the chunks/entities FKs point here)."""
    await store.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, chunk_count) "
        "VALUES (?, ?, ?, 'text', ?)",
        doc_id,
        tenant,
        f"bench-ops/{doc_id}",
        chunk_count,
    )


def _synthetic_chunks(doc_id: str, count: int, mutation: int) -> list[Chunk]:
    """``count`` chunks for one doc; the last ``mutation`` hashes differ."""
    chunks: list[Chunk] = []
    for index in range(count):
        text = f"bench chunk {index}: participants discuss adoption, pricing, churn."
        if mutation and index >= count - mutation:
            text += f" mutation {mutation} rewrites this chunk body."
        chunks.append(
            Chunk(
                document_id=doc_id,
                text=text,
                source_type="text",
                sibling_order=index,
                chunk_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            )
        )
    return chunks


async def chunk_write_samples(iterations: int) -> list[float]:
    """Per-iteration ms: store_chunks_duckdb 32 chunks, new + update pass."""
    samples: list[float] = []
    with tempfile.TemporaryDirectory(prefix="bench-ops-chunk-") as tmp:
        store = await open_store(_migrated_scratch(Path(tmp)))
        try:
            tenant = str(uuid.uuid4())
            for _ in range(iterations):
                doc_id = str(uuid.uuid4())
                await _insert_document(store, tenant, doc_id, CHUNK_COUNT)
                started = time.perf_counter()
                await store_chunks_duckdb(store, tenant, _synthetic_chunks(doc_id, CHUNK_COUNT, 0))
                await store_chunks_duckdb(
                    store, tenant, _synthetic_chunks(doc_id, CHUNK_COUNT, UPDATE_MUTATIONS)
                )
                samples.append((time.perf_counter() - started) * MS_PER_S)
        finally:
            await store.close()
    return samples


async def entrel_write_samples(iterations: int) -> list[float]:
    """Per-iteration ms: the ingest store's 500-entity + 500-relation writes."""
    samples: list[float] = []
    with tempfile.TemporaryDirectory(prefix="bench-ops-entrel-") as tmp:
        store = await open_store(_migrated_scratch(Path(tmp)))
        try:
            tenant = str(uuid.uuid4())
            doc_id = str(uuid.uuid4())
            await _insert_document(store, tenant, doc_id, CHUNK_COUNT)
            chunks = _synthetic_chunks(doc_id, CHUNK_COUNT, 0)
            chunk_ids = [str(chunk.chunk_id) for chunk in chunks]
            await store_chunks_duckdb(store, tenant, chunks)  # untimed FK seeding
            ingest_store = PostgresIngestStore(store, tenant_id=tenant)
            for run in range(iterations):
                entities = [
                    Entity(
                        name=f"bench-e-{run}-{index}",
                        entity_type="CONCEPT",
                        source_type="text",
                        source_document_id=doc_id,
                    )
                    for index in range(ROW_COUNT)
                ]
                started = time.perf_counter()
                id_map = await ingest_store.store_entities(entities)
                relations = [
                    Relation(
                        source_entity_id=id_map[entities[index].entity_id],
                        target_entity_id=id_map[entities[(index + 1) % ROW_COUNT].entity_id],
                        relation_type="REFERENCES",
                        chunk_id=chunk_ids[index % CHUNK_COUNT],
                    )
                    for index in range(ROW_COUNT)
                ]
                written = await ingest_store.store_relations(relations)
                samples.append((time.perf_counter() - started) * MS_PER_S)
                if written != ROW_COUNT:
                    raise AssertionError(f"store_relations wrote {written} of {ROW_COUNT}.")
        finally:
            await store.close()
    return samples


async def graph_batch_samples(iterations: int) -> list[float]:
    """Per-iteration ms: graph batch_add_entities + batch_add_relations, 500 + 500."""
    samples: list[float] = []
    with tempfile.TemporaryDirectory(prefix="bench-ops-graph-") as tmp:
        store = await open_store(_migrated_scratch(Path(tmp)))
        try:
            tenant = str(uuid.uuid4())
            doc_id = str(uuid.uuid4())
            await _insert_document(store, tenant, doc_id, 1)
            graph = DuckDbGraphStore(store.duplicate_connection(), tenant_id=tenant)
            for run in range(iterations):
                entities = [
                    Entity(
                        name=f"bench-g-{run}-{index}",
                        entity_type="CONCEPT",
                        source_type="text",
                        source_document_id=doc_id,
                    )
                    for index in range(ROW_COUNT)
                ]
                started = time.perf_counter()
                ids = await graph.batch_add_entities(entities)
                relations = [
                    Relation(
                        source_entity_id=ids[index],
                        target_entity_id=ids[(index + 1) % ROW_COUNT],
                        relation_type="REFERENCES",
                    )
                    for index in range(ROW_COUNT)
                ]
                await graph.batch_add_relations(relations)
                samples.append((time.perf_counter() - started) * MS_PER_S)
        finally:
            await store.close()
    return samples
