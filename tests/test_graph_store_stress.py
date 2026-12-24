"""Adversarial stress on the graph store seams (Wave-3 Lane S, TEST-ONLY).

Hermetic DuckDB leg: migrated tmp ``.duckdb`` file, ``DuckDbGraphStore``
over a duplicate gateway connection, no Ollama, no network. The edges:
duplicate entity ids (same key dedupes; a colliding id under a different
name must not half-write), a self-loop relation (stored, and traversals
must stay bounded), a relation with a missing endpoint (single and batch,
each with a zero-partial-row check), and a bounded bulk insert of 2000
entities followed by queries.

The PostgresGraphStore leg of the same matrix lives in
``tests/test_graph_store_pg_stress.py``; this host has no asyncpg, so that
module skips with a named reason (the [postgres] extra is absent).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_store import DuckDbGraphStore
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.utils.models import Entity, Relation

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
BULK_ENTITIES = 2000  # the lane's bounded-resource ceiling for graph bulk


@pytest.fixture
async def store(tmp_path: Path) -> Any:
    db = tmp_path / "graph-stress.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    store = DuckDbGraphStore(gateway.duplicate_connection(), tenant_id=TENANT)
    try:
        yield store
    finally:
        await store.close()
        await gateway.close()


def _entity(name: str, entity_id: str | None = None) -> Entity:
    return Entity(
        entity_id=entity_id or str(uuid4()),
        name=name,
        entity_type="CONCEPT",
        source_type="text",
    )


async def _count(store: Any, table: str) -> int:
    rows = await store._fetch(f"SELECT count(*) AS c FROM {table}", [])
    return int(rows[0]["c"])


# ---------------------------------------------------------------------------
# Duplicate entity ids
# ---------------------------------------------------------------------------


async def test_duplicate_entity_key_dedupes_to_canonical_id(store: Any) -> None:
    first = await store.add_entity(_entity("Alpha"))
    again = await store.add_entity(_entity("Alpha", entity_id=first))

    assert again == first
    assert await _count(store, "entities") == 1


async def test_colliding_entity_id_under_new_name_raises_and_rolls_back(store: Any) -> None:
    """A taken entity_id re-used for a NEW name raises; no partial row lands."""
    import duckdb

    first = await store.add_entity(_entity("Alpha"))
    with pytest.raises(duckdb.ConstraintException):  # the primary-key violation
        await store.add_entity(_entity("Beta", entity_id=first))

    assert await _count(store, "entities") == 1


# ---------------------------------------------------------------------------
# Self-loop relation
# ---------------------------------------------------------------------------


async def test_self_loop_is_stored_and_traversal_stays_bounded(store: Any) -> None:
    entity_id = await store.add_entity(_entity("Looper"))
    relation_id = await store.add_relation(
        Relation(
            source_entity_id=entity_id,
            target_entity_id=entity_id,
            relation_type="REFERENCES",
            extractor_id="stress",
        )
    )

    assert relation_id
    relations = await store.get_entity_relations(entity_id)
    assert [str(r.relation_id) for r in relations] == [relation_id]
    walk = await store.bfs(entity_id, max_depth=3)
    assert list(walk["visited"]) == [entity_id]  # no infinite loop through the self-edge


# ---------------------------------------------------------------------------
# Missing endpoints
# ---------------------------------------------------------------------------


async def test_relation_missing_endpoint_raises_and_persists_nothing(store: Any) -> None:
    entity_id = await store.add_entity(_entity("Anchor"))
    import duckdb

    with pytest.raises(duckdb.ConstraintException):  # the foreign-key violation
        await store.add_relation(
            Relation(
                source_entity_id=entity_id,
                target_entity_id=str(uuid4()),
                relation_type="REFERENCES",
                extractor_id="stress",
            )
        )

    assert await _count(store, "relations") == 0


async def test_batch_relation_missing_endpoint_rolls_back_whole_batch(store: Any) -> None:
    import duckdb

    entity_id = await store.add_entity(_entity("Anchor"))
    good = Relation(
        source_entity_id=entity_id,
        target_entity_id=entity_id,
        relation_type="REFERENCES",
        extractor_id="stress",
    )
    bad = Relation(
        source_entity_id=entity_id,
        target_entity_id=str(uuid4()),
        relation_type="REFERENCES",
        extractor_id="stress",
    )
    with pytest.raises(duckdb.ConstraintException):  # the foreign-key violation
        await store.batch_add_relations([bad, good])

    assert await _count(store, "relations") == 0  # atomic: the good row rolls back too


# ---------------------------------------------------------------------------
# Bounded bulk insert + query
# ---------------------------------------------------------------------------


async def test_bulk_2000_entities_land_and_answer_queries(store: Any) -> None:
    entities = [_entity(f"Entity {i:04d}") for i in range(BULK_ENTITIES)]
    ids = await store.batch_add_entities(entities)

    assert len(ids) == BULK_ENTITIES
    assert len(set(ids)) == BULK_ENTITIES
    fetched = await store.get_entity(ids[0])
    assert fetched is not None and fetched.name == "Entity 0000"
    hits = await store.search_entities("Entity 19")
    assert len(hits) == 100  # names 1900..1999


async def test_bulk_batch_duplicate_keys_dedupe_first_wins(store: Any) -> None:
    entities = [_entity(f"Entity {i:04d}") for i in range(BULK_ENTITIES)]
    first_ids = await store.batch_add_entities(entities)
    again_ids = await store.batch_add_entities(entities[:50])

    assert again_ids == first_ids[:50]
    assert await _count(store, "entities") == BULK_ENTITIES


async def test_batch_colliding_entity_ids_raise_atomically(store: Any) -> None:
    """One entity_id for two names inside ONE batch: raise, land nothing."""
    import duckdb

    shared = str(uuid4())
    with pytest.raises(duckdb.ConstraintException):  # the primary-key violation
        await store.batch_add_entities(
            [_entity("Alpha", entity_id=shared), _entity("Beta", entity_id=shared)]
        )

    assert await _count(store, "entities") == 0
