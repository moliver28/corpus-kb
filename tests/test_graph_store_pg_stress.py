"""Postgres leg of the graph-store stress matrix (Lane S, TEST-ONLY).

Same adversarial edges as ``tests/test_graph_store_stress.py`` (duplicate
entity ids, self-loop relation, relation with a missing endpoint, bounded
2000-entity bulk insert), driven through the real ``PostgresGraphStore``
on the throwaway research database harness (tests/research_db.py).

Skip contract: the module skips with a named reason wherever the harness
cannot run — asyncpg absent (the [postgres] extra) or the app/admin roles
not provisioned on this host. Every skip names its cause; none errors.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("asyncpg")

from corpus_kb.storage.graph_store import PostgresGraphStore
from corpus_kb.utils.models import Entity, Relation

pytestmark = [pytest.mark.requires_postgres, pytest.mark.asyncio]

TENANT = "00000000-0000-0000-0000-000000000001"
BULK_ENTITIES = 2000  # the lane's bounded-resource ceiling for graph bulk
# Module-owned throwaway database name (review #3); must stay a bare
# identifier — research_db guards DB_NAME with a bare-identifier regex.
PG_STRESS_DB_NAME = "corpus_kb_tgstore_test"


@pytest.fixture(scope="module")
def stress_dsn() -> Any:
    """One throwaway database with the full schema, or a named skip."""
    import research_db
    from conftest import _postgres_superuser_reason

    reason = _postgres_superuser_reason()
    if reason is not None:
        pytest.skip(reason)
    # Review #3: research_db's unpatched DB_NAME is the session scratch DB
    # (CORPUS_KB_TEST_DB, or the pid-suffixed default), so an unpatched
    # create/drop here wipes it for every later research consumer
    # (full-suite ordering poison — precedent: test_research_report_fixture
    # and test_inductive_engine_db). Patch to a module-owned name before
    # create, and restore the bindings after, mirroring those precedents.
    original_db_name = research_db.DB_NAME
    original_dsn = research_db.DSN
    research_db.DB_NAME = PG_STRESS_DB_NAME
    research_db.DSN = f"{research_db.BASE_DSN}/{PG_STRESS_DB_NAME}"
    try:
        try:
            dsn = asyncio.run(research_db.create_research_db())
        except Exception as exc:
            pytest.skip(
                f"Postgres graph-stress harness unavailable: {type(exc).__name__}: {exc}"
            )
        yield dsn
        asyncio.run(research_db.drop_research_db())
    finally:
        research_db.DB_NAME = original_db_name
        research_db.DSN = original_dsn


@pytest.fixture
async def store(stress_dsn: str) -> Any:
    import asyncpg

    pool = await asyncpg.create_pool(stress_dsn, min_size=1, max_size=2)
    graph_store = PostgresGraphStore(pool, tenant_id=TENANT)
    # Review #2: the database is module-scoped, so every test must start
    # from empty graph tables or the count assertions lie — a prior test's
    # self-loop row flips the zero-rows check, and dedupe saw 2003 vs 2000.
    # entity_id_aliases holds the FK into entities, so it truncates too.
    conn = await pool.acquire()
    try:
        await conn.execute("TRUNCATE relations, entity_id_aliases, entities")
    finally:
        await pool.release(conn)
    try:
        yield graph_store
    finally:
        await graph_store.close()
        await pool.close()


def _entity(name: str, entity_id: str | None = None) -> Entity:
    return Entity(
        entity_id=entity_id or str(uuid4()),
        name=name,
        entity_type="CONCEPT",
        source_type="text",
    )


async def _count(store: PostgresGraphStore, table: str) -> int:
    # Review #4: entities carries FORCE ROW LEVEL SECURITY (schema.sql)
    # filtered on the app.current_tenant_id GUC, so a bare count reads 0
    # and lies. Count on one connection with the store's own tenant set.
    async with store._pool.acquire() as conn:
        try:
            await conn.execute(
                "SELECT set_config('app.current_tenant_id', $1, false)", store._tenant_id
            )
            row = await conn.fetchrow(f"SELECT count(*) AS c FROM {table}")
        finally:
            await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", "")
    return int(row["c"]) if row else 0


async def test_duplicate_entity_key_dedupes_to_canonical_id(store: Any) -> None:
    first = await store.add_entity(_entity("Alpha"))
    again = await store.add_entity(_entity("Alpha", entity_id=first))

    assert again == first
    assert await _count(store, "entities") == 1


async def test_colliding_entity_id_under_new_name_raises_and_persists_nothing(store: Any) -> None:
    import asyncpg

    first = await store.add_entity(_entity("Alpha"))
    with pytest.raises(asyncpg.UniqueViolationError):  # the primary-key violation
        await store.add_entity(_entity("Beta", entity_id=first))

    assert await _count(store, "entities") == 1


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
    assert list(walk["visited"]) == [entity_id]


async def test_relation_missing_endpoint_raises_and_persists_nothing(store: Any) -> None:
    import asyncpg

    entity_id = await store.add_entity(_entity("Anchor"))
    with pytest.raises(asyncpg.ForeignKeyViolationError):  # the foreign-key violation
        await store.add_relation(
            Relation(
                source_entity_id=entity_id,
                target_entity_id=str(uuid4()),
                relation_type="REFERENCES",
                extractor_id="stress",
            )
        )

    assert await _count(store, "relations") == 0


async def test_bulk_2000_entities_land_and_answer_queries(store: Any) -> None:
    entities = [_entity(f"Entity {i:04d}") for i in range(BULK_ENTITIES)]
    ids = await store.batch_add_entities(entities)

    assert len(ids) == BULK_ENTITIES
    assert len(set(ids)) == BULK_ENTITIES
    fetched = await store.get_entity(ids[0])
    assert fetched is not None and fetched.name == "Entity 0000"
    hits = await store.search_entities("Entity 19")
    assert len(hits) == 100


async def test_batch_duplicate_keys_dedupe_first_wins(store: Any) -> None:
    entities = [_entity(f"Entity {i:04d}") for i in range(BULK_ENTITIES)]
    first_ids = await store.batch_add_entities(entities)
    again_ids = await store.batch_add_entities(entities[:50])

    assert again_ids == first_ids[:50]
    assert await _count(store, "entities") == BULK_ENTITIES
