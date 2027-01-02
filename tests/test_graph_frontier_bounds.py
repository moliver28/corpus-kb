"""Bounded graph traversal: BFS and traverse stay linear on dense/cyclic graphs.

Regression coverage for RB-01 (BFS exponential blowup on cycles) and RB-02
(traverse simple-path enumeration) across the shared SQL builders and the
DuckDB/Postgres stores.
"""

from __future__ import annotations

import os
import time
import uuid
from uuid import UUID

import duckdb
import pytest

from corpus_kb.handlers.graph_handler import BFS_MAX_DEPTH, GraphHandler
from corpus_kb.storage.duckdb_store import DuckDbGraphStore
from corpus_kb.storage.graph_frontier import bfs_sql
from corpus_kb.storage.graph_store import PostgresGraphStore

TENANT = "00000000-0000-0000-0000-000000000001"

_DUCKDB_DDL = (
    """CREATE TABLE entities (entity_id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL,
       name VARCHAR NOT NULL, entity_type VARCHAR NOT NULL, source_document_id VARCHAR,
       metadata VARCHAR, UNIQUE (tenant_id, name, entity_type))""",
    """CREATE TABLE relations (relation_id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL,
       source_entity_id VARCHAR NOT NULL, target_entity_id VARCHAR NOT NULL,
       relation_type VARCHAR NOT NULL, weight DOUBLE, metadata VARCHAR, chunk_id VARCHAR,
       confidence DOUBLE, extractor_id VARCHAR(100),
       UNIQUE (tenant_id, source_entity_id, target_entity_id, relation_type, chunk_id))""",
    """CREATE TABLE entity_id_aliases (tenant_id VARCHAR NOT NULL,
       alias_entity_id VARCHAR NOT NULL, entity_id VARCHAR NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
       PRIMARY KEY (tenant_id, alias_entity_id))""",
)

_PG_DDL = (
    """CREATE TABLE entities (entity_id UUID PRIMARY KEY, tenant_id UUID NOT NULL,
       name TEXT NOT NULL, entity_type TEXT NOT NULL, source_document_id UUID,
       metadata JSONB DEFAULT '{}',
       UNIQUE (tenant_id, name, entity_type))""",
    """CREATE TABLE relations (relation_id UUID PRIMARY KEY, tenant_id UUID NOT NULL,
       source_entity_id UUID NOT NULL, target_entity_id UUID NOT NULL,
       relation_type TEXT NOT NULL, weight DOUBLE PRECISION, metadata JSONB DEFAULT '{}',
       chunk_id UUID, confidence DOUBLE PRECISION, extractor_id VARCHAR(100))""",
    """CREATE TABLE entity_id_aliases (tenant_id UUID NOT NULL,
       alias_entity_id UUID NOT NULL, entity_id UUID NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
       PRIMARY KEY (tenant_id, alias_entity_id))""",
)


def _make_duckdb(
    nodes: list[str], edges: list[tuple[str, str]]
) -> tuple[duckdb.DuckDBPyConnection, DuckDbGraphStore]:
    conn = duckdb.connect(":memory:")
    for statement in _DUCKDB_DDL:
        conn.execute(statement)
    for node in nodes:
        conn.execute(
            "INSERT INTO entities VALUES (?,?,?,?,'','{}')",
            [node, TENANT, f"N-{node}", "concept"],
        )
    for index, (source, target) in enumerate(edges):
        conn.execute(
            "INSERT INTO relations VALUES (?,?,?,?,?,1.0,'{}',NULL,NULL,NULL)",
            [f"r{index}", TENANT, source, target, "rel"],
        )
    return conn, DuckDbGraphStore(conn, tenant_id=TENANT)


async def test_duckdb_bfs_cycles_stay_bounded_at_every_depth() -> None:
    """A 2-node cycle resolves instantly and visits each node once."""
    _conn, store = _make_duckdb(["a", "b"], [("a", "b"), ("b", "a")])
    for depth in (8, 12, 16):
        started = time.perf_counter()
        result = await store.bfs("a", max_depth=depth)
        assert time.perf_counter() - started < 1.0
        assert result["visited"] == {"a": 0, "b": 1}


async def test_duckdb_bfs_k5_at_max_depth_is_bounded() -> None:
    """K5 at the handler's max depth stays instant with the full visited set."""
    nodes = list("abcde")
    edges = [(source, target) for source in nodes for target in nodes if source != target]
    _conn, store = _make_duckdb(nodes, edges)
    expected = {"a": 0, **dict.fromkeys(nodes[1:], 1)}
    for depth in (4, 6, 7, BFS_MAX_DEPTH):
        started = time.perf_counter()
        result = await store.bfs("a", max_depth=depth)
        assert time.perf_counter() - started < 1.0
        assert result["visited"] == expected


async def test_duckdb_bfs_work_budget_caps_visited() -> None:
    """The per-level work budget caps how many nodes one BFS expands."""
    nodes = list("abcde")
    edges = [(source, target) for source in nodes for target in nodes if source != target]
    conn, _store = _make_duckdb(nodes, edges)
    sql, args = bfs_sql(8, TENANT, "a", work_budget=2)
    rows = conn.execute(sql, args).fetchall()
    visited = {str(row[1]): int(row[0]) for row in rows}
    assert visited["a"] == 0
    assert len(visited) <= 3


async def test_duckdb_traverse_dense_graph_is_bounded() -> None:
    """K9 at depth 8 and K15 at the default depth return quickly."""
    nodes = [f"n{index}" for index in range(9)]
    edges = [(source, target) for source in nodes for target in nodes if source != target]
    _conn, store = _make_duckdb(nodes, edges)
    for depth in (4, 6, 7, 8):
        started = time.perf_counter()
        rows = await store.traverse("n0", max_depth=depth)
        assert time.perf_counter() - started < 1.0
        assert [row["entity_id"] for row in rows] == nodes[1:]

    nodes15 = [f"n{index}" for index in range(15)]
    edges15 = [(source, target) for source in nodes15 for target in nodes15 if source != target]
    _conn15, store15 = _make_duckdb(nodes15, edges15)
    started = time.perf_counter()
    rows = await store15.traverse("n0", max_depth=5)
    assert time.perf_counter() - started < 1.0
    assert len(rows) == 14


async def test_handler_traverse_dense_graph_is_bounded() -> None:
    """The handler path (depth past the fast path) stays bounded on K9."""
    nodes = [str(UUID(int=index + 1)) for index in range(9)]
    edges = [(source, target) for source in nodes for target in nodes if source != target]
    _conn, store = _make_duckdb(nodes, edges)
    handler = GraphHandler(store, config={"graph": {"max_hops": 8}})
    started = time.perf_counter()
    envelope = await handler.handle_graph_traverse(
        UUID(TENANT), UUID(nodes[0]), max_depth=8, limit=100
    )
    assert time.perf_counter() - started < 1.0
    assert envelope["status"] == "success"
    assert len(envelope["result"]) == 8
    assert envelope["truncated"] is False


@pytest.mark.requires_postgres
async def test_postgres_bfs_k5_at_max_depth_is_bounded() -> None:
    """PostgresGraphStore BFS on K5 stays instant at the max depth."""
    import asyncpg

    from tests.research_db import SUPER_DSN

    db_name = f"corpus_kb_frontier_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(SUPER_DSN)
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}"')
        dsn = SUPER_DSN.rsplit("/", 1)[0] + f"/{db_name}"
        conn = await asyncpg.connect(dsn)
        for statement in _PG_DDL:
            await conn.execute(statement)
        nodes = [str(uuid.uuid5(uuid.NAMESPACE_DNS, f"frontier-{index}")) for index in range(5)]
        for index, node in enumerate(nodes):
            await conn.execute(
                "INSERT INTO entities (entity_id, tenant_id, name, entity_type) "
                "VALUES ($1,$2,$3,$4)",
                node,
                TENANT,
                f"N{index}",
                "concept",
            )
        for source in nodes:
            for target in nodes:
                if source != target:
                    await conn.execute(
                        "INSERT INTO relations (relation_id, tenant_id, source_entity_id, "
                        "target_entity_id, relation_type) VALUES ($1,$2,$3,$4,$5)",
                        str(uuid.uuid4()),
                        TENANT,
                        source,
                        target,
                        "rel",
                    )
        await conn.close()
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3)
        try:
            store = PostgresGraphStore(pool, tenant_id=TENANT)
            expected = {nodes[0]: 0, **dict.fromkeys(nodes[1:], 1)}
            for depth in (4, 6, 7, BFS_MAX_DEPTH):
                started = time.perf_counter()
                result = await store.bfs(nodes[0], max_depth=depth)
                assert time.perf_counter() - started < 1.0
                assert result["visited"] == expected
        finally:
            await pool.close()
    finally:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            db_name,
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        await admin.close()
