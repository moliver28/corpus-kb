"""Tests for AgeGraphStore (Apache AGE Cypher backend).

Layers:
  (a) ABC conformance — all 10 GraphStore methods with matching signatures.
  (b) SQL/Cypher construction via an in-memory fake pool (graph name, LOAD
      'age', search_path, parameterized agtype args, no string interpolation).
  (c) Mocked CRUD happy paths returning correct model objects.
  (d) Live degraded probe vs PG16 without AGE — clear, loud error.
  (e) Live AGE-present roundtrip — service-gated skip (deferred to F3 docker).
"""

from __future__ import annotations

import inspect
import json
from typing import Any
from uuid import uuid4

import pytest

from corpus_kb.errors import ValidationError
from corpus_kb.storage.age_graph_store import AgeGraphStore, AgeUnavailableError
from corpus_kb.storage.graph_store import DEFAULT_TENANT_ID, GraphStore
from corpus_kb.utils.models import Chunk, Document, Entity, Relation

TENANT_A = "00000000-0000-0000-0000-00000000000a"
TENANT_B = "00000000-0000-0000-0000-00000000000b"


def agjson(value: object) -> str:
    """Encode a value the way agtype text reaches asyncpg (JSON form)."""
    return json.dumps(value)


# ============================================================================
# Fakes (in-memory, record every call)
# ============================================================================


class FakeTransaction:
    async def __aenter__(self) -> FakeTransaction:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeConnection:
    """asyncpg.Connection fake: records calls, routes canned fetch responses."""

    def __init__(self, *, age_present: bool = True) -> None:
        self.age_present = age_present
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []
        self.fetch_result: list[dict[str, Any]] = []
        self.fetchrow_result: dict[str, Any] | None = None
        self.fetch_responses: list[tuple[str, list[dict[str, Any]]]] = []
        self.fetch_sequences: dict[str, list[list[dict[str, Any]]]] = {}
        #: What the entity_id_aliases lookup answers (None = unknown id).
        self.alias_hit: str | None = None

    def add_fetch_response(self, needle: str, rows: list[dict[str, Any]]) -> None:
        self.fetch_responses.append((needle, rows))

    def add_fetch_sequence(self, needle: str, responses: list[list[dict[str, Any]]]) -> None:
        self.fetch_sequences[needle] = [list(rows) for rows in responses]

    async def execute(self, sql: str, *args: Any) -> str:
        self.calls.append(("execute", sql, args))
        return "OK"

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append(("fetchrow", sql, args))
        if "pg_extension" in sql:
            return {"ok": self.age_present}
        if "ag_graph" in sql:
            return {"ok": self.age_present}
        return self.fetchrow_result

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.calls.append(("fetchval", sql, args))
        if "entity_id_aliases" in sql:
            return self.alias_hit
        return None

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append(("fetch", sql, args))
        for needle, responses in self.fetch_sequences.items():
            if needle in sql and responses:
                return responses.pop(0)
        for needle, rows in self.fetch_responses:
            if needle in sql:
                return rows
        return self.fetch_result

    def transaction(self) -> FakeTransaction:
        return FakeTransaction()

    def alias_lookups(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (sql, args)
            for (method, sql, args) in self.calls
            if method == "fetchval" and "entity_id_aliases" in sql
        ]


class FakePool:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self.acquire_count = 0
        self.release_count = 0

    async def acquire(self) -> FakeConnection:
        self.acquire_count += 1
        return self._conn

    async def release(self, conn: FakeConnection) -> None:
        self.release_count += 1


@pytest.fixture
def conn() -> FakeConnection:
    return FakeConnection()


@pytest.fixture
def pool(conn: FakeConnection) -> FakePool:
    return FakePool(conn)


@pytest.fixture
def store(pool: FakePool) -> AgeGraphStore:
    return AgeGraphStore(pool)


def make_entity(name: str = "Widget", entity_type: str = "CLASS") -> Entity:
    return Entity(name=name, entity_type=entity_type, source_type="code")


def cypher_calls(conn: FakeConnection) -> list[tuple[str, tuple[Any, ...]]]:
    return [(sql, args) for (m, sql, args) in conn.calls if "cypher(" in sql]


# ============================================================================
# (a) ABC conformance
# ============================================================================


def test_all_ten_methods_exist_with_abc_conformant_signatures() -> None:
    assert issubclass(AgeGraphStore, GraphStore)
    expected = [
        "add_entity",
        "add_relation",
        "get_entity",
        "search_entities",
        "get_entity_relations",
        "bfs",
        "close",
        "transaction",
        "add_document",
        "add_chunk",
    ]
    for name in expected:
        assert name in AgeGraphStore.__dict__, f"{name} not implemented"
        impl_sig = inspect.signature(getattr(AgeGraphStore, name))
        abc_sig = inspect.signature(getattr(GraphStore, name))
        assert list(impl_sig.parameters.values()) == list(abc_sig.parameters.values()), (
            f"{name} parameters diverge from GraphStore ABC"
        )
        assert impl_sig.return_annotation == abc_sig.return_annotation, (
            f"{name} return annotation diverges from GraphStore ABC"
        )


def test_age_graph_store_instantiates(pool: FakePool) -> None:
    store = AgeGraphStore(pool)
    assert store is not None


# ============================================================================
# (b) Connection setup + cypher/SQL construction
# ============================================================================


async def test_connection_setup_loads_age_and_sets_search_path(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    await store.search_entities("x")
    executed = [sql for (m, sql, _a) in conn.calls if m == "execute"]
    assert "LOAD 'age'" in executed
    # ag_catalog last: resolvable for cypher/agtype/opclass, never a target
    # for the store's relational statements.
    assert 'SET search_path = "$user", public, ag_catalog' in executed
    assert any("set_config('app.current_tenant_id'" in sql for sql in executed)
    probed = [sql for (m, sql, _a) in conn.calls if m == "fetchrow"]
    assert any("pg_extension" in sql for sql in probed)
    assert any("ag_catalog.ag_graph" in sql for sql in probed)


async def test_cypher_calls_use_corpus_kb_graph_and_agtype_params(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    await store.search_entities("Widget", entity_type="CLASS")
    calls = cypher_calls(conn)
    assert calls, "expected at least one cypher() call"
    for sql, args in calls:
        assert "cypher('corpus_kb'" in sql
        assert "$$" in sql
        assert "$1::agtype" in sql
        assert len(args) == 1
    params = json.loads(calls[-1][1][0])
    assert params["tenant_id"] == DEFAULT_TENANT_ID
    assert params["name"] == "Widget"
    assert params["entity_type"] == "CLASS"


async def test_search_entities_does_not_interpolate_untrusted_input(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    malicious = "x'); DROP TABLE entities; --"
    await store.search_entities(malicious)
    sql, args = cypher_calls(conn)[-1]
    assert malicious not in sql
    params = json.loads(args[0])
    assert params["name"] == malicious


async def test_bfs_does_not_interpolate_untrusted_start_id(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    malicious = "1 OR 1=1; DELETE"
    await store.bfs(malicious, max_depth=2)
    for sql, args in cypher_calls(conn):
        assert malicious not in sql
        assert json.loads(args[0])["start_id"] == malicious


@pytest.mark.parametrize("bad_depth", ["abc", "1; DROP TABLE", "", None, 0, -5, 26])
async def test_bfs_depth_is_int_cast_and_bounded(store: AgeGraphStore, bad_depth: object) -> None:
    with pytest.raises(ValidationError):
        await store.bfs("eid", max_depth=bad_depth)


# ============================================================================
# (c) Mocked CRUD happy paths
# ============================================================================


async def test_add_entity_merges_and_returns_id(conn: FakeConnection, store: AgeGraphStore) -> None:
    entity = make_entity()
    conn.fetch_result = [{"entity_id": agjson(entity.entity_id)}]
    result = await store.add_entity(entity)
    assert result == entity.entity_id
    sql, args = cypher_calls(conn)[-1]
    assert "MERGE (e:Entity" in sql
    # Create-only fill via coalesce: AGE cannot parse "ON CREATE SET"
    # (apache/age#1619), so a matched vertex must keep its stored id.
    assert "coalesce(e.entity_id" in sql
    params = json.loads(args[0])
    assert params["name"] == "Widget"
    assert params["entity_type"] == "CLASS"
    assert params["tenant_id"] == DEFAULT_TENANT_ID


async def test_add_relation_merges_between_matched_entities(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    relation = Relation(source_entity_id="src-1", target_entity_id="tgt-1", relation_type="CALLS")
    conn.fetch_result = [{"relation_id": agjson(relation.relation_id)}]
    result = await store.add_relation(relation)
    assert result == relation.relation_id
    sql, args = cypher_calls(conn)[-1]
    assert "MATCH (s:Entity), (t:Entity)" in sql
    assert "MERGE (s)-[r:REL" in sql
    params = json.loads(args[0])
    assert params["source_entity_id"] == "src-1"
    assert params["target_entity_id"] == "tgt-1"
    assert params["relation_type"] == "CALLS"
    assert params["weight"] == 1.0


async def test_add_relation_missing_endpoints_raises(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    relation = Relation(
        source_entity_id="ghost-1", target_entity_id="ghost-2", relation_type="CALLS"
    )
    conn.fetch_result = []
    with pytest.raises(ValidationError, match="not found"):
        await store.add_relation(relation)


async def test_get_entity_returns_model(conn: FakeConnection, store: AgeGraphStore) -> None:
    conn.fetch_result = [
        {
            "entity_id": agjson("eid-1"),
            "name": agjson("Widget"),
            "entity_type": agjson("CLASS"),
            "metadata": agjson({"k": "v"}),
            "source_document_id": agjson("doc-9"),
        }
    ]
    entity = await store.get_entity("eid-1")
    assert entity is not None
    assert entity.entity_id == "eid-1"
    assert entity.name == "Widget"
    assert entity.entity_type == "CLASS"
    assert entity.metadata == {"k": "v"}
    assert entity.source_document_id == "doc-9"


async def test_get_entity_returns_none_when_absent(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    conn.fetch_result = []
    assert await store.get_entity("missing") is None


async def test_search_entities_returns_models_case_insensitive(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    conn.fetch_result = [
        {
            "entity_id": agjson("eid-1"),
            "name": agjson("WidgetFactory"),
            "entity_type": agjson("CLASS"),
            "metadata": agjson({}),
            "source_document_id": agjson(None),
        }
    ]
    results = await store.search_entities("widget")
    assert len(results) == 1
    assert results[0].name == "WidgetFactory"
    sql, _args = cypher_calls(conn)[-1]
    assert "toLower" in sql
    assert "CONTAINS" in sql


async def test_get_entity_relations_returns_models(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    conn.fetch_result = [
        {
            "relation_id": agjson("rel-1"),
            "source_entity_id": agjson("eid-1"),
            "target_entity_id": agjson("eid-2"),
            "relation_type": agjson("CALLS"),
            "weight": agjson(2.5),
            "metadata": agjson({}),
        }
    ]
    relations = await store.get_entity_relations("eid-1")
    assert len(relations) == 1
    assert relations[0].relation_id == "rel-1"
    assert relations[0].weight == 2.5
    sql, _args = cypher_calls(conn)[-1]
    assert "MATCH (e:Entity)-[r:REL]" in sql


async def test_bfs_returns_visited_with_min_depths(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    conn.add_fetch_response("RETURN a.entity_id AS eid", [{"eid": agjson("start")}])
    conn.add_fetch_sequence(
        "RETURN DISTINCT b.entity_id AS eid",
        [
            [{"eid": agjson("b")}, {"eid": agjson("b")}],
            [{"eid": agjson("c")}, {"eid": agjson("start")}],
            [],
        ],
    )
    result = await store.bfs("start", max_depth=3)
    assert result == {
        "start_entity_id": "start",
        "max_depth": 3,
        "visited": {"start": 0, "b": 1, "c": 2},
    }
    traversals = [sql for sql, _a in cypher_calls(conn) if "RETURN DISTINCT b.entity_id" in sql]
    assert len(traversals) == 3
    assert all("[:REL*" not in sql for sql in traversals)
    assert "LIMIT 9999" in traversals[0]
    assert "LIMIT 9998" in traversals[1]


async def test_bfs_unknown_start_returns_empty_visited(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    conn.fetch_result = []
    result = await store.bfs("ghost", max_depth=2)
    assert result == {"start_entity_id": "ghost", "max_depth": 2, "visited": {}}


async def test_add_document_upserts_with_on_conflict(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    document = Document(path="/src/x.py", source_type="code", content="...", size_bytes=10)
    conn.fetchrow_result = {"doc_id": document.document_id}
    result = await store.add_document(document)
    assert result == document.document_id
    inserts = [sql for (m, sql, _a) in conn.calls if "INSERT INTO documents" in sql]
    assert inserts
    assert "ON CONFLICT" in inserts[-1]


async def test_add_chunk_uses_sibling_order_as_index(
    conn: FakeConnection, store: AgeGraphStore
) -> None:
    chunk = Chunk(document_id="doc-1", text="def f(): pass", source_type="code", sibling_order=7)
    conn.fetchrow_result = {"chunk_id": chunk.chunk_id}
    result = await store.add_chunk(chunk)
    assert result == chunk.chunk_id
    inserts = [(sql, args) for (m, sql, args) in conn.calls if "INSERT INTO chunks" in sql]
    assert inserts
    assert inserts[-1][1][3] == 7


async def test_transaction_wraps_writes_on_one_connection(
    conn: FakeConnection, pool: FakePool, store: AgeGraphStore
) -> None:
    async with store.transaction():
        await store.add_entity(make_entity())
        await store.add_entity(make_entity("Other"))
    assert pool.acquire_count == 1
    assert pool.release_count == 1
    tenant_sets = [args for (m, sql, args) in conn.calls if "set_config" in sql]
    assert len(tenant_sets) == 1


async def test_close_is_noop(pool: FakePool, store: AgeGraphStore) -> None:
    await store.close()
    assert pool.acquire_count == 0


# ============================================================================
# Adversarial: tenant context must not leak across pooled connections
# ============================================================================


async def test_tenant_context_scoped_per_store(conn: FakeConnection, pool: FakePool) -> None:
    store_a = AgeGraphStore(pool, tenant_id=TENANT_A)
    store_b = AgeGraphStore(pool, tenant_id=TENANT_B)
    await store_a.add_entity(make_entity())
    await store_b.search_entities("Widget")
    tenant_sets = [args for (m, sql, args) in conn.calls if "set_config" in sql]
    # Session GUC lifecycle: A set on acquire, RESET to '' on release, then B
    # set for the second store, reset again — a pooled connection never
    # carries one store's tenant into another's statements.
    assert tenant_sets == [(TENANT_A,), ("",), (TENANT_B,), ("",)]
    write_sql, write_args = [
        (sql, args) for sql, args in cypher_calls(conn) if "MERGE (e:Entity" in sql
    ][-1]
    read_sql, read_args = cypher_calls(conn)[-1]
    assert json.loads(write_args[0])["tenant_id"] == TENANT_A
    assert json.loads(read_args[0])["tenant_id"] == TENANT_B
    assert TENANT_A not in read_sql and TENANT_B not in write_sql


# ============================================================================
def _store_for(conn: FakeConnection) -> AgeGraphStore:
    """A store over this fake connection (fresh probe state per call)."""
    return AgeGraphStore(FakePool(conn))


# (c2) Alias-id resolution — the relational connection answers before cypher
# ============================================================================


async def test_alias_id_resolves_before_the_cypher_call(conn: FakeConnection) -> None:
    """get_entity by a CLI-returned alias id looks the canonical id up on
    the relational connection, then matches the vertex by it."""
    canonical = "00000000-0000-0000-0000-00000000a001"
    conn.alias_hit = canonical
    conn.fetch_result = [
        {
            "entity_id": agjson(canonical),
            "name": agjson("Widget"),
            "entity_type": agjson("CLASS"),
            "metadata": agjson({}),
            "source_document_id": agjson(None),
        }
    ]
    entity = await _store_for(conn).get_entity("alias-uuid")
    assert entity is not None
    assert entity.entity_id == canonical
    lookups = conn.alias_lookups()
    assert len(lookups) == 1, "one alias lookup, on the relational connection"
    sql, args = lookups[0]
    assert "$1" in sql and "$2" in sql, "parameterized lookup, never interpolated"
    assert args == (DEFAULT_TENANT_ID, "alias-uuid"), "tenant binds first (RLS scope)"
    params = json.loads(cypher_calls(conn)[-1][1][0])
    assert params["entity_id"] == canonical, "cypher matches the CANONICAL vertex id"


async def test_relations_and_walks_resolve_alias_ids(conn: FakeConnection) -> None:
    """relations / neighbors / traverse / bfs send the canonical id to cypher."""
    canonical = "00000000-0000-0000-0000-00000000a002"
    conn.alias_hit = canonical
    conn.add_fetch_response("RETURN a.entity_id AS eid", [{"eid": agjson(canonical)}])
    s = _store_for(conn)
    await s.get_entity_relations("alias-uuid")
    await s.neighbors("alias-uuid", hops=1)
    await s.traverse("alias-uuid", max_depth=1)
    bfs = await s.bfs("alias-uuid", max_depth=2)
    param_sets = [json.loads(args[0]) for _sql, args in cypher_calls(conn)]
    assert param_sets, "every read matched through cypher"
    assert any("start_id" in params for params in param_sets)
    for params in param_sets:
        for key in ("entity_id", "start_id"):
            if key in params:
                assert params[key] == canonical, "no cypher call ever sees the alias id"
    assert bfs["start_entity_id"] == canonical, "the bfs envelope names the canonical id"


async def test_unknown_alias_id_keeps_the_caller_id(conn: FakeConnection) -> None:
    """An id with no alias row passes through: callers keep their error paths."""
    conn.fetch_result = []
    assert await _store_for(conn).get_entity("ghost") is None
    params = json.loads(cypher_calls(conn)[-1][1][0])
    assert params["entity_id"] == "ghost"


# ============================================================================
# (d) Live degraded probe — PG16 without AGE must raise a clear error
# ============================================================================


@pytest.mark.requires_postgres
async def test_live_degraded_probe_raises_clear_error_without_age(research_dsn: str) -> None:
    import asyncpg

    # The live probe rides the session throwaway database (env-derived, rule
    # 20): it only needs a reachable Postgres whose AGE state it checks.
    pool = await asyncpg.create_pool(research_dsn, min_size=1, max_size=1, timeout=3)
    try:
        async with pool.acquire() as conn:
            age_present = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'age')"
            )
        if age_present:
            pytest.skip("AGE present — degraded contract covered by mocked tests")
        store = AgeGraphStore(pool)
        with pytest.raises(AgeUnavailableError) as excinfo:
            await store.search_entities("anything")
        message = str(excinfo.value).lower()
        assert "apache age" in message
        assert "extension" in message
        assert "corpus_kb" in message
        assert "postgresgraphstore" in message
    finally:
        await pool.close()


# ============================================================================
# (e) Live AGE-present roundtrip — service-gated (deferred to F3 docker)
# ============================================================================


@pytest.mark.requires_postgres
async def test_live_age_roundtrip_when_available(research_dsn: str) -> None:
    import asyncpg

    # Session throwaway database (env-derived, rule 20): the full research
    # schema is present, so the AGE-present roundtrip can write entities.
    pool = await asyncpg.create_pool(research_dsn, min_size=1, max_size=2, timeout=3)
    try:
        async with pool.acquire() as conn:
            age_present = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'age')"
            )
        if not age_present:
            pytest.skip(
                "Apache AGE not installed — live cypher execution deferred to "
                "F3 docker (PG17 + AGE)"
            )
        store = AgeGraphStore(pool)
        e1 = make_entity("AgeRoundtripA")
        e2 = make_entity("AgeRoundtripB")
        eid1 = await store.add_entity(e1)
        eid2 = await store.add_entity(e2)
        assert await store.add_entity(e1) == eid1  # upsert is stable
        fetched = await store.get_entity(eid1)
        assert fetched is not None and fetched.name == "AgeRoundtripA"
        relation = Relation(source_entity_id=eid1, target_entity_id=eid2, relation_type="CALLS")
        rid = await store.add_relation(relation)
        relations = await store.get_entity_relations(eid1)
        assert any(r.relation_id == rid for r in relations)
        found = await store.search_entities("AgeRoundtrip")
        assert {e.name for e in found} >= {"AgeRoundtripA", "AgeRoundtripB"}
        bfs = await store.bfs(eid1, max_depth=2)
        assert bfs["visited"][eid1] == 0
        assert bfs["visited"][eid2] == 1
        # Alias parity (#492): seed what the shared projection writes for a
        # duplicate add-entity, then read the vertex through the alias id.
        alias_id = str(uuid4())
        async with pool.acquire() as conn:
            await conn.execute(
                "SELECT set_config('app.current_tenant_id', $1, false)", DEFAULT_TENANT_ID
            )
            await conn.execute(
                "INSERT INTO entities (entity_id, tenant_id, name, entity_type, metadata) "
                "VALUES ($1, $2, $3, $4, $5::jsonb) ON CONFLICT DO NOTHING",
                eid1,
                DEFAULT_TENANT_ID,
                "AgeRoundtripA",
                "CLASS",
                json.dumps({}),
            )
            await conn.execute(
                "INSERT INTO entity_id_aliases (tenant_id, alias_entity_id, entity_id) "
                "VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                DEFAULT_TENANT_ID,
                alias_id,
                eid1,
            )
            await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", "")
        try:
            by_alias = await store.get_entity(alias_id)
            assert by_alias is not None and by_alias.entity_id == eid1
            walks = await store.neighbors(alias_id, hops=1)
            assert any(row["entity_id"] == eid2 for row in walks)
        finally:
            async with pool.acquire() as conn:
                await conn.execute(
                    "SELECT set_config('app.current_tenant_id', $1, false)", DEFAULT_TENANT_ID
                )
                await conn.execute(
                    "DELETE FROM entity_id_aliases WHERE tenant_id = $1 AND alias_entity_id = $2",
                    DEFAULT_TENANT_ID,
                    alias_id,
                )
                await conn.execute("DELETE FROM entities WHERE entity_id = $1", eid1)
                await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", "")
    finally:
        await pool.close()
