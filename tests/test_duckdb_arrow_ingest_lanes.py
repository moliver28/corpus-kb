"""Converted ingest + research write lanes on the DuckDB Arrow path (Wave 2b).

Each test replays a converted lane end to end on a migrated file database:
the statements store batch (write-once counts), the tool-path chunk and
vector writes (degraded mirror included), the shadow tree (per-level
Arrow inserts with engine-generated ids resolved through the metadata
key), the research dual-write (turn texts, speaker/unit batch with the
speaker join, the two-arm vector update, the exchange link lane, and the
embedding-cache put).
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from corpus_kb._setup.migrate import run_duckdb_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

TENANT = "a0000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"


@pytest.fixture
async def migrated_gateway(duckdb_path: Any) -> Any:
    run_duckdb_migrations(duckdb_path_to_conn_string(str(duckdb_path)))
    from corpus_kb.storage.gateway import DuckDbGateway

    gateway = await DuckDbGateway.connect(str(duckdb_path))
    try:
        yield gateway
    finally:
        await gateway.close()


async def _seed_doc(gateway: Any, doc_id: str = DOC) -> str:
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, 'lane.md', 'text', 'h')",
        doc_id,
        TENANT,
    )
    return doc_id


def _make_atom(chunk_id: str, text: str, name: str) -> Any:
    from corpus_kb.statements.atomize import StatementAtom
    from corpus_kb.utils.models import Entity

    return StatementAtom(
        chunk_id=chunk_id,
        document_id=DOC,
        text=text,
        template_id="t",
        start_char=0,
        end_char=len(text),
        entities=[
            Entity(
                entity_id=str(uuid4()),
                name=name,
                entity_type="concept",
                source_type="text",
                source_document_id=DOC,
            )
        ],
        exchange_id=None,
    )


async def test_statement_store_batch_counts_and_idempotence(migrated_gateway: Any) -> None:
    from corpus_kb.statements.store import StatementStore

    gateway = migrated_gateway
    await _seed_doc(gateway)
    await gateway.arrow_insert(
        "chunks",
        [
            {
                "chunk_id": str(uuid4()),
                "tenant_id": TENANT,
                "doc_id": DOC,
                "chunk_index": 0,
                "text": "c",
            }
        ],
    )
    chunk_id = await gateway.fetchval("SELECT chunk_id FROM chunks LIMIT 1")
    atoms = [_make_atom(chunk_id, f"statement {i}", f"e{i}") for i in range(6)]
    store = StatementStore(gateway, TENANT)
    written = await store.store_statements(atoms, model_version="mv", prompt_version="pv")
    assert written == 6
    replay = await store.store_statements(atoms)
    assert replay == 0
    meta = await gateway.fetchval("SELECT metadata FROM statements LIMIT 1")
    assert json.loads(meta) == {"model_version": "mv", "prompt_version": "pv"}


async def test_store_vectors_arrow_lands_planes_and_mirror(migrated_gateway: Any) -> None:
    from corpus_kb.tools.ingest_store_chunks import store_chunks_duckdb, store_vectors
    from corpus_kb.tools.ingest_store_vectors_arrow import vector_row
    from corpus_kb.utils.models import Chunk

    gateway = migrated_gateway
    await _seed_doc(gateway)
    chunks = [
        Chunk(
            chunk_id=str(uuid4()),
            document_id=DOC,
            text=f"chunk {i}",
            source_type="text",
            sibling_order=i,
            chunk_hash=f"hash{i}",
            embedding=[0.25] * 2560,
        )
        for i in range(4)
    ]
    needs = await store_chunks_duckdb(gateway, TENANT, chunks)
    assert len(needs) == 4
    v1024 = {chunk.chunk_id: [0.5] * 1024 for chunk in chunks}
    rows = [vector_row(TENANT, chunk, "m", 2560, v1024) for chunk in chunks]
    landed = await store_vectors(gateway, TENANT, rows)
    assert landed == 4
    mirrored = await gateway.fetchval("SELECT count(*) FROM chunks WHERE degraded = FALSE")
    assert mirrored == 4
    widths = await gateway.fetchrow(
        "SELECT length(embedding) AS main, length(vector_1024) AS slice FROM chunks_vectors LIMIT 1"
    )
    assert widths is not None
    assert (widths["main"], widths["slice"]) == (2560, 1024)
    # Re-embed overwrites, never duplicates.
    landed_again = await store_vectors(gateway, TENANT, rows)
    assert landed_again == 4
    total = await gateway.fetchval("SELECT count(*) FROM chunks_vectors")
    assert total == 4


async def test_shadow_writer_duckdb_lane(migrated_gateway: Any) -> None:
    from corpus_kb.chunking.hierarchy_tree import (
        LEVEL_CHILD,
        LEVEL_CHUNK,
        LEVEL_PARENT,
        HierarchyNode,
        HierarchyTree,
    )
    from corpus_kb.tools.shadow_writer import ShadowIngestWriter

    gateway = migrated_gateway
    await _seed_doc(gateway)
    node = lambda level, key, seq, parent=None: HierarchyNode(  # noqa: E731
        key=key,
        level=level,
        seq=seq,
        text=f"{key} text",
        token_count=2,
        start_char=seq,
        end_char=seq + 2,
        boundary="para",
        parent_key=parent,
    )
    tree = HierarchyTree(
        doc_id=DOC,
        path="main",
        nodes=(
            node(LEVEL_PARENT, "p1", 0),
            node(LEVEL_CHUNK, "c1", 1, "p1"),
            node(LEVEL_CHUNK, "c2", 2, "p1"),
            node(LEVEL_CHILD, "k1", 3, "c1"),
        ),
    )
    writer = ShadowIngestWriter(gateway, TENANT)
    chunk_count, vector_count = await writer.store_tree(
        tree, vectors_1024={"c1": [0.5] * 1024}, embedding_model="m"
    )
    assert (chunk_count, vector_count) == (4, 1)
    children = await gateway.fetchval(
        "SELECT count(*) FROM shadow_chunks WHERE parent_id IS NOT NULL"
    )
    assert children == 3
    stored = await gateway.fetchrow(
        "SELECT length(embedding) AS width, dimensions FROM shadow_vectors"
    )
    assert stored is not None
    assert stored["width"] == 1024


async def test_research_batch_lane_units_and_exchanges(migrated_gateway: Any) -> None:
    from uuid import UUID

    from corpus_kb.projections.research import _common
    from corpus_kb.projections.research._common_batch import cache_put_duck
    from corpus_kb.projections.research._exchanges_batch import (
        apply_vector_updates_duck,
        link_exchanges_duck,
    )
    from corpus_kb.tools.pipeline.unit_sink import UnitSink

    gateway = migrated_gateway
    await _seed_doc(gateway)
    tenant, doc = UUID(TENANT), UUID(DOC)
    texts = {f"{i:064x}": f"turn {i}" for i in range(3)}
    assert await _common.store_turn_texts(gateway, tenant, texts) == 3
    turns = [
        {
            "seq": i,
            "speaker": "P1",
            "text_sha256": f"{i:064x}",
            "role": "participant",
            "t_start": float(i),
            "t_end": float(i + 1),
            "is_codable": True,
        }
        for i in range(3)
    ]
    sink = UnitSink(gateway, tenant)
    async with gateway.transaction(TENANT) as conn:
        written = await sink.store_units(conn, doc, None, turns, texts)
    assert written == 3
    speaker = await gateway.fetchrow(
        "SELECT speaker_id FROM research_speakers WHERE raw_label = 'P1'"
    )
    assert speaker is not None
    resolved = await gateway.fetchval(
        "SELECT count(*) FROM research_units WHERE speaker_id IS NOT NULL"
    )
    assert resolved == 3
    vector = [0.25] * 2560
    async with gateway.transaction(TENANT) as conn:
        updated = await apply_vector_updates_duck(
            conn,
            tenant,
            doc,
            "research_units",
            "text_sha256",
            [(sha, vector, "m", "2560", 2560) for sha in texts],
        )
    assert updated == 3
    planes = await gateway.fetchrow(
        "SELECT length(embedding) AS d1024, length(embedding_256) AS d256,"
        " length(embedding_2560) AS d2560 FROM research_units LIMIT 1"
    )
    assert planes is not None
    assert (planes["d1024"], planes["d256"], planes["d2560"]) == (1024, 256, 2560)
    async with gateway.transaction(TENANT) as conn:
        embed_texts = await link_exchanges_duck(
            conn,
            tenant,
            doc,
            [(0, [1], [2], None, "adjacency", None, 0.5, "q", "Q: x A: y", None, None)],
            "prefix",
            {},
        )
    assert len(embed_texts) == 1
    linked = await gateway.fetchval(
        "SELECT count(*) FROM research_units WHERE exchange_id IS NOT NULL"
    )
    assert linked == 2
    async with gateway.transaction(TENANT) as conn:
        await cache_put_duck(conn, tenant, "b" * 64, "m", "2560", [0.5] * 1024, vector)
    cached = await gateway.fetchrow(
        "SELECT dim, length(embedding) AS d1024, length(embedding_2560) AS d2560"
        " FROM embedding_cache"
    )
    assert cached is not None
    assert cached["dim"] == 1024
    assert cached["d2560"] == 2560


async def test_legacy_vector_rows_leave_2560_plane(migrated_gateway: Any) -> None:
    """A mixed batch: 2560-native rows set the plane, 1024 rows never do."""
    from uuid import UUID

    from corpus_kb.projections.research import _common
    from corpus_kb.projections.research._exchanges_batch import (
        apply_vector_updates_duck,
        link_exchanges_duck,  # noqa: F401
    )
    from corpus_kb.tools.pipeline.unit_sink import UnitSink

    gateway = migrated_gateway
    await _seed_doc(gateway)
    tenant, doc = UUID(TENANT), UUID(DOC)
    texts = {"1" * 64: "turn one", "2" * 64: "turn two"}
    await _common.store_turn_texts(gateway, tenant, texts)
    turns = [
        {"seq": i, "speaker": "P1", "text_sha256": sha, "role": "participant", "is_codable": True}
        for i, sha in enumerate(texts)
    ]
    sink = UnitSink(gateway, tenant)
    async with gateway.transaction(TENANT) as conn:
        await sink.store_units(conn, doc, None, turns, texts)
    legacy = [1.0] + [0.0] * 1023
    native = [1.0] + [0.0] * 2559
    async with gateway.transaction(TENANT) as conn:
        updated = await apply_vector_updates_duck(
            conn,
            tenant,
            doc,
            "research_units",
            "text_sha256",
            [("1" * 64, legacy, "m", "1024", 1024), ("2" * 64, native, "m", "2560", 2560)],
        )
    assert updated == 2
    row = await gateway.fetchrow(
        "SELECT text_sha256, embedding_2560 FROM research_units ORDER BY text_sha256"
    )
    assert row is not None
    assert row["embedding_2560"] is None  # legacy row keeps the plane unset
