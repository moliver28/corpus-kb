"""GraphHandler scopes every store call to the caller tenant (RB-03).

The server wiring builds one GraphStore. Before the fix, GraphHandler
accepted ``tenant_id`` and dropped it, so a tenant-B caller read the
default tenant's graph. These tests use the real DuckDbGraphStore and pin
cross-tenant refusal plus same-tenant visibility on every read surface.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from corpus_kb.handlers.graph_handler import GraphHandler
from corpus_kb.storage.age_graph_store import AgeGraphStore
from corpus_kb.storage.duckdb_store import DuckDbGraphStore
from corpus_kb.storage.graph_store import PostgresGraphStore
from corpus_kb.utils.models import Entity, Relation

TENANT_A = "00000000-0000-0000-0000-00000000000a"
TENANT_B = "00000000-0000-0000-0000-00000000000b"
TENANT_A_UUID = UUID(TENANT_A)
TENANT_B_UUID = UUID(TENANT_B)

_DDL = (
    "CREATE TABLE entities (entity_id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL, "
    "name VARCHAR NOT NULL, entity_type VARCHAR NOT NULL, source_document_id VARCHAR, "
    "metadata VARCHAR, UNIQUE (tenant_id, name, entity_type))",
    "CREATE TABLE relations (relation_id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL, "
    "source_entity_id VARCHAR NOT NULL, target_entity_id VARCHAR NOT NULL, "
    "relation_type VARCHAR NOT NULL, weight DOUBLE, metadata VARCHAR, chunk_id VARCHAR, "
    "confidence DOUBLE, extractor_id VARCHAR(100), "
    "UNIQUE (tenant_id, source_entity_id, target_entity_id, relation_type, chunk_id))",
    "CREATE TABLE entity_id_aliases (tenant_id VARCHAR NOT NULL, alias_entity_id VARCHAR NOT NULL, "
    "entity_id VARCHAR NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "PRIMARY KEY (tenant_id, alias_entity_id))",
)


async def _seeded_store() -> tuple[DuckDbGraphStore, str, str]:
    import duckdb

    conn = duckdb.connect(":memory:")
    for statement in _DDL:
        conn.execute(statement)
    store = DuckDbGraphStore(conn, tenant_id=TENANT_A)
    secret_id = str(uuid4())
    other_id = str(uuid4())
    await store.add_entity(
        Entity(
            entity_id=secret_id,
            name="tenant-a-secret",
            entity_type="concept",
            tenant_id=TENANT_A,
            source_type="code",
        )
    )
    await store.add_entity(
        Entity(
            entity_id=other_id,
            name="tenant-a-other",
            entity_type="concept",
            tenant_id=TENANT_A,
            source_type="code",
        )
    )
    await store.add_relation(
        Relation(
            relation_id=str(uuid4()),
            source_entity_id=secret_id,
            target_entity_id=other_id,
            relation_type="LINKS",
            tenant_id=TENANT_A,
        )
    )
    return store, secret_id, other_id


async def test_tenant_b_reads_nothing_from_tenant_a() -> None:
    store, secret_id, _other_id = await _seeded_store()
    handler = GraphHandler(store)

    assert await handler.handle_search_graph(TENANT_B_UUID, "secret") == []
    assert await handler.handle_bfs(TENANT_B_UUID, UUID(secret_id), max_depth=2) == []
    assert await handler.handle_get_entity_relations(TENANT_B_UUID, UUID(secret_id)) == []
    neighbors = await handler.handle_graph_neighbors(TENANT_B_UUID, UUID(secret_id))
    assert neighbors["result"] == []
    traverse = await handler.handle_graph_traverse(TENANT_B_UUID, UUID(secret_id), max_depth=4)
    assert traverse["result"] == []


async def test_tenant_a_still_reads_its_own_graph() -> None:
    store, secret_id, other_id = await _seeded_store()
    handler = GraphHandler(store)

    found = await handler.handle_search_graph(TENANT_A_UUID, "secret")
    assert [row["entity_id"] for row in found] == [secret_id]

    visited = await handler.handle_bfs(TENANT_A_UUID, UUID(secret_id), max_depth=1)
    assert {row["entity_id"] for row in visited} == {secret_id, other_id}

    relations = await handler.handle_get_entity_relations(TENANT_A_UUID, UUID(secret_id))
    assert len(relations) == 1
    assert relations[0]["source_entity_id"] == secret_id
    assert relations[0]["target_name"] == "tenant-a-other"

    neighbors = await handler.handle_graph_neighbors(
        TENANT_A_UUID, UUID(secret_id), hops=1, direction="both"
    )
    assert [row["entity_id"] for row in neighbors["result"]] == [other_id]


def test_every_store_backend_has_a_tenant_scoped_view() -> None:
    class _Pool:
        pass

    pool = cast(Any, _Pool())
    conn = cast(Any, object())
    pg = PostgresGraphStore(pool, tenant_id=TENANT_A)
    age = AgeGraphStore(pool, tenant_id=TENANT_A)
    duck = DuckDbGraphStore(conn, tenant_id=TENANT_A)
    for store in (pg, age, duck):
        scoped = store.for_tenant(TENANT_B)
        assert scoped is not store
        assert scoped._tenant_id == TENANT_B
        assert store._tenant_id == TENANT_A


@pytest.mark.parametrize("tenant", [TENANT_A, TENANT_B])
async def test_tenant_id_type_is_stringified(tenant: str) -> None:
    store, secret_id, _ = await _seeded_store()
    handler = GraphHandler(store)
    rows = await handler.handle_search_graph(UUID(tenant), "tenant-a-secret")
    assert bool(rows) is (tenant == TENANT_A)
    assert all(row["entity_id"] == secret_id for row in rows)
