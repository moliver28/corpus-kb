"""DuckDB Arrow write lane tests (Wave 2b).

The helper contract: one registered Arrow table per statement, PG-format
status tags with the LANDED count, guard parity with ``execute``, tx-scope
membership, native ``FLOAT[k]`` vector columns (including row-level
nulls), and the storage-lane conversions (``document_content_sha``,
``embed_rows``). The tool/research lanes have their own module.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from corpus_kb._setup.migrate import run_duckdb_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

TENANT = "a0000000-0000-0000-0000-000000000001"


@pytest.fixture
async def migrated_gateway(duckdb_path: Any) -> Any:
    """A migrated DuckDB file behind the gateway."""
    run_duckdb_migrations(duckdb_path_to_conn_string(str(duckdb_path)))
    from corpus_kb.storage.gateway import DuckDbGateway

    gateway = await DuckDbGateway.connect(str(duckdb_path))
    try:
        yield gateway
    finally:
        await gateway.close()


async def _seed_document(gateway: Any, doc_id: str = "d0000000-0000-0000-0000-000000000001") -> str:
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, 'arrow.md', 'text', 'h')",
        doc_id,
        TENANT,
    )
    return doc_id


async def _seed_chunks(gateway: Any, doc_id: str, count: int) -> list[str]:
    chunk_ids = [str(uuid4()) for _ in range(count)]
    await gateway.arrow_insert(
        "chunks",
        [
            {
                "chunk_id": chunk_id,
                "tenant_id": TENANT,
                "doc_id": doc_id,
                "chunk_index": index,
                "text": f"chunk {index}",
            }
            for index, chunk_id in enumerate(chunk_ids)
        ],
        conflict_sql="ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING",
    )
    return chunk_ids


async def test_arrow_insert_tag_and_rows(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    await _seed_document(gateway)
    chunk_ids = await _seed_chunks(gateway, "d0000000-0000-0000-0000-000000000001", 3)
    vectors = [[0.1 * (i % 3)] * 2560 for i in range(3)]
    tag = await gateway.arrow_insert(
        "chunks_vectors",
        [
            {
                "chunk_id": chunk_ids[i],
                "tenant_id": TENANT,
                "embedding": vectors[i],
                "embedding_model": "m",
                "degraded": False,
            }
            for i in range(3)
        ],
        vector_columns={"embedding": 2560},
        conflict_sql="ON CONFLICT (chunk_id) DO NOTHING",
    )
    assert tag == "INSERT 0 3"
    stored = await gateway.fetchval("SELECT count(*) FROM chunks_vectors")
    assert stored == 3
    row = await gateway.fetchrow(
        "SELECT length(embedding) AS width, embedding_model FROM chunks_vectors WHERE chunk_id = ?",
        chunk_ids[0],
    )
    assert row is not None
    assert row["width"] == 2560
    assert row["embedding_model"] == "m"


async def test_arrow_insert_landed_count_on_conflict(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    await _seed_document(gateway)
    rows = [
        {"doc_id": "d0000000-0000-0000-0000-000000000001", "tenant_id": TENANT, "content_sha": "x"}
    ]
    first = await gateway.arrow_insert(
        "document_content_sha",
        rows,
        conflict_sql="ON CONFLICT (doc_id) DO UPDATE SET content_sha = EXCLUDED.content_sha,"
        " updated_at = NOW()",
    )
    repeat = await gateway.arrow_insert(
        "document_content_sha",
        [
            {
                "doc_id": "d0000000-0000-0000-0000-000000000001",
                "tenant_id": TENANT,
                "content_sha": "y",
            }
        ],
        conflict_sql="ON CONFLICT (doc_id) DO UPDATE SET content_sha = EXCLUDED.content_sha,"
        " updated_at = NOW()",
    )
    assert first == "INSERT 0 1"
    assert repeat == "INSERT 0 1"  # DO UPDATE always reports its one row
    stored = await gateway.fetchval("SELECT content_sha FROM document_content_sha")
    assert stored == "y"
    nothing = await gateway.arrow_insert(
        "document_content_sha",
        rows,
        conflict_sql="ON CONFLICT (doc_id) DO NOTHING",
    )
    assert nothing == "INSERT 0 0"


async def test_arrow_insert_duplicate_keys_do_nothing(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    doc_id = await _seed_document(gateway)
    chunk_ids = await _seed_chunks(gateway, doc_id, 1)
    sha = "a" * 64
    tag = await gateway.arrow_insert(
        "statements",
        [
            {
                "statement_id": str(uuid4()),
                "tenant_id": TENANT,
                "chunk_id": chunk_ids[0],
                "document_id": "d0000000-0000-0000-0000-000000000001",
                "statement_hash": sha,
                "text": "s",
                "template_id": "t",
                "template_version": "1",
                "entities": "{}",
                "metadata": "{}",
            },
            {
                "statement_id": str(uuid4()),
                "tenant_id": TENANT,
                "chunk_id": chunk_ids[0],
                "document_id": "d0000000-0000-0000-0000-000000000001",
                "statement_hash": sha,
                "text": "s",
                "template_id": "t",
                "template_version": "1",
                "entities": "{}",
                "metadata": "{}",
            },
        ],
        casts={"entities": "JSON", "metadata": "JSON"},
        conflict_sql="ON CONFLICT (tenant_id, statement_hash, chunk_id) DO NOTHING",
    )
    assert tag == "INSERT 0 1"


async def test_arrow_null_vector_row(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    await _seed_document(gateway)
    chunk_ids = await _seed_chunks(gateway, "d0000000-0000-0000-0000-000000000001", 2)
    tag = await gateway.arrow_insert(
        "chunks_vectors",
        [
            {
                "chunk_id": chunk_ids[0],
                "tenant_id": TENANT,
                "embedding": None,
                "embedding_model": "m",
                "degraded": True,
            },
            {
                "chunk_id": chunk_ids[1],
                "tenant_id": TENANT,
                "embedding": [0.5] * 2560,
                "embedding_model": "m",
                "degraded": False,
            },
        ],
        vector_columns={"embedding": 2560},
        conflict_sql="ON CONFLICT (chunk_id) DO NOTHING",
    )
    assert tag == "INSERT 0 2"
    nulls = await gateway.fetchval("SELECT count(*) FROM chunks_vectors WHERE embedding IS NULL")
    assert nulls == 1


async def test_arrow_update_reports_matched_rows(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    await _seed_document(gateway)
    chunk_ids = await _seed_chunks(gateway, "d0000000-0000-0000-0000-000000000001", 2)
    tag = await gateway.arrow_update(
        "UPDATE chunks SET degraded = v.d FROM {view} v"
        " WHERE chunks.chunk_id = CAST(v.chunk_id AS UUID)",
        "chunks",
        [{"chunk_id": chunk_id, "d": True} for chunk_id in chunk_ids],
    )
    assert tag == "UPDATE 2"
    degraded = await gateway.fetchval("SELECT count(*) FROM chunks WHERE degraded = TRUE")
    assert degraded == 2


async def test_arrow_write_rejects_corpus_qualified(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    with pytest.raises(Exception, match="corpus"):
        await gateway.arrow_insert("corpus.other", [{"a": 1}])


async def test_arrow_insert_empty_rows_is_noop(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    assert await gateway.arrow_insert("chunks", []) == "INSERT 0 0"
    assert await gateway.arrow_update(
        "UPDATE chunks SET text = v.t FROM {view} v", "chunks", []
    ) == ("UPDATE 0")


async def test_arrow_insert_rides_transaction_scope(migrated_gateway: Any) -> None:
    gateway = migrated_gateway
    await _seed_document(gateway)
    with pytest.raises(RuntimeError, match="boom"):
        async with gateway.transaction(TENANT) as tx:
            await tx.arrow_insert(
                "document_content_sha",
                [
                    {
                        "doc_id": "d0000000-0000-0000-0000-000000000001",
                        "tenant_id": TENANT,
                        "content_sha": "z",
                    }
                ],
            )
            raise RuntimeError("boom")
    stored = await gateway.fetchval("SELECT count(*) FROM document_content_sha")
    assert stored == 0
