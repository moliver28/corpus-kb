"""DuckDB entity/relation batch writes keep the loop's row semantics (W3-b).

The per-row loop in ``PostgresIngestStore.store_entities``/``store_relations``
became ONE ``INSERT .. SELECT unnest .. RETURNING`` statement per write
(``ingest_store_entrel``).
These tests pin the contract on a real migrated DuckDB file: first-stored
row wins per key, a known entity row is fetched and never rewritten (the
FK wall), relation conflicts insert-only with an honest landed count, and
NULL ``chunk_id`` keys stay distinct so they insert every time. One
statement-count double pins one INSERT per write under one transaction.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools.ingest_store_entrel import (
    store_entities_duckdb,
    store_relations_duckdb,
)
from corpus_kb.utils.models import Entity, Relation

pytestmark = [pytest.mark.asyncio]

TENANT = "00000000-0000-0000-0000-000000000002"


class _RecordingTxGateway:
    """Statement-count double: one INSERT per write, echo RETURNING ids.

    The INSERT..RETURNING statement answers one landed id per input row
    (the driver's array binds), so every key lands and the conflict-fetch
    branch stays shut. Nothing here reaches a database.
    """

    def __init__(self) -> None:
        self.sql: list[str] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, object]]:
        self.sql.append(sql)
        if "RETURNING" not in sql:
            return []
        if "INSERT INTO entities" in sql:
            ids, names, types = args[0], args[2], args[3]
            return [
                {"entity_id": entity_id, "name": name, "entity_type": entity_type}
                for entity_id, name, entity_type in zip(ids, names, types, strict=False)
            ]
        if "INSERT INTO relations" in sql:
            return [{"relation_id": value} for value in args[0]]
        return []

    def transaction(self, tenant_id: str) -> _RecordingTx:
        return _RecordingTx(self)


class _RecordingTx:
    """Yields the gateway itself, like a real DuckDB transaction scope."""

    def __init__(self, outer: _RecordingTxGateway) -> None:
        self._outer = outer

    async def __aenter__(self) -> _RecordingTxGateway:
        return self._outer

    async def __aexit__(self, *exc: object) -> bool:
        return False


@pytest.fixture
async def entrel_gateway(tmp_path: Path):
    """A migrated tmp .duckdb file with one document and chunks c-1..c-3.

    The relations.chunk_id FK needs real chunk rows to point at.
    """
    path = tmp_path / "entrel.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, chunk_count)"
        " VALUES ('d-1', $1, 'entrel-test', 'text', 3)",
        TENANT,
    )
    await gateway.executemany(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text, source_type)"
        " VALUES ($1, $2, 'd-1', $3, 'body', 'text')",
        [(f"c-{i}", TENANT, i) for i in (1, 2, 3)],
    )
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


def _entity(name: str) -> Entity:
    return Entity(
        name=name,
        entity_type="CONCEPT",
        source_type="text",
        source_document_id=None,
        extractor_id="stub",
    )


async def _entity_rows(gateway: DuckDbGateway) -> list[tuple[str, str]]:
    rows = await gateway.fetch(
        "SELECT name, entity_id::text AS eid FROM entities WHERE tenant_id = $1 ORDER BY name",
        TENANT,
    )
    return [(str(row["name"]), str(row["eid"])) for row in rows]


async def _relation_rows(gateway: DuckDbGateway) -> list[tuple[str, str | None]]:
    rows = await gateway.fetch(
        "SELECT relation_id::text AS rid, chunk_id FROM relations WHERE tenant_id = $1",
        TENANT,
    )
    return [(str(row["rid"]), row["chunk_id"]) for row in rows]


async def test_entity_probe_maps_known_rows_and_never_rewrites(
    entrel_gateway: DuckDbGateway,
) -> None:
    alpha, beta = _entity("Alpha"), _entity("Beta")
    first_map = await store_entities_duckdb(entrel_gateway, TENANT, [alpha, beta])
    assert first_map == {alpha.entity_id: alpha.entity_id, beta.entity_id: beta.entity_id}
    stored = dict(await _entity_rows(entrel_gateway))

    # A re-store carries fresh extraction ids; the canonical id must win,
    # and the stored row keeps its id (fetched, never rewritten).
    again = [_entity("Alpha"), _entity("Gamma")]
    second_map = await store_entities_duckdb(entrel_gateway, TENANT, again)
    assert second_map[again[0].entity_id] == stored["Alpha"]
    assert second_map[again[1].entity_id] == again[1].entity_id
    assert (await _entity_rows(entrel_gateway))[0][1] == stored["Alpha"]


async def test_entity_intra_batch_duplicate_maps_to_the_first(
    entrel_gateway: DuckDbGateway,
) -> None:
    first, second = _entity("Alpha"), _entity("Alpha")
    id_map = await store_entities_duckdb(entrel_gateway, TENANT, [first, second])
    assert id_map == {first.entity_id: first.entity_id, second.entity_id: first.entity_id}
    assert len(await _entity_rows(entrel_gateway)) == 1


async def test_relation_conflicts_insert_only_with_honest_count(
    entrel_gateway: DuckDbGateway,
) -> None:
    alpha, beta = _entity("Alpha"), _entity("Beta")
    await store_entities_duckdb(entrel_gateway, TENANT, [alpha, beta])

    def _relation(chunk_id: str | None) -> Relation:
        return Relation(
            source_entity_id=alpha.entity_id,
            target_entity_id=beta.entity_id,
            relation_type="REFERENCES",
            chunk_id=chunk_id,
        )

    assert await store_relations_duckdb(entrel_gateway, TENANT, [_relation("c-1")], None, None) == 1
    # Same conflict key (a fresh extraction mints a fresh relation id):
    # insert-only, the count says zero landed.
    assert await store_relations_duckdb(entrel_gateway, TENANT, [_relation("c-1")], None, None) == 0
    # A different chunk_id is a different key: it lands.
    assert await store_relations_duckdb(entrel_gateway, TENANT, [_relation("c-2")], None, None) == 1
    # Intra-batch duplicate: one lands, one is a no-op, the count stays honest.
    assert (
        await store_relations_duckdb(
            entrel_gateway, TENANT, [_relation("c-3"), _relation("c-3")], None, None
        )
        == 1
    )
    assert len(await _relation_rows(entrel_gateway)) == 3


async def test_relation_null_chunk_keys_stay_distinct(
    entrel_gateway: DuckDbGateway,
) -> None:
    alpha, beta = _entity("Alpha"), _entity("Beta")
    await store_entities_duckdb(entrel_gateway, TENANT, [alpha, beta])

    def _null_pair() -> list[Relation]:
        # Fresh ids per store, like production (a re-run mints new ids):
        # a re-used relation_id would violate the PK, loop and batch alike.
        return [
            Relation(
                source_entity_id=alpha.entity_id,
                target_entity_id=beta.entity_id,
                relation_type="REFERENCES",
                chunk_id=None,
            ),
            Relation(
                source_entity_id=beta.entity_id,
                target_entity_id=alpha.entity_id,
                relation_type="REFERENCES",
                chunk_id=None,
            ),
        ]

    # NULL never matches the probe join, and the unique index treats NULLs
    # as distinct: every store lands and counts, exactly like the loop.
    assert await store_relations_duckdb(entrel_gateway, TENANT, _null_pair(), None, None) == 2
    assert await store_relations_duckdb(entrel_gateway, TENANT, _null_pair(), None, None) == 2
    null_rows = await _relation_rows(entrel_gateway)
    assert len(null_rows) == 4 and all(row[1] is None for row in null_rows)


async def test_recording_gateway_pins_one_statement_per_write() -> None:
    gateway = _RecordingTxGateway()
    entities = [_entity("Alpha"), _entity("Beta")]
    id_map = await store_entities_duckdb(gateway, TENANT, entities)
    assert id_map == {
        entities[0].entity_id: entities[0].entity_id,
        entities[1].entity_id: entities[1].entity_id,
    }
    relations = [
        Relation(
            source_entity_id=entities[0].entity_id,
            target_entity_id=entities[1].entity_id,
            relation_type="REFERENCES",
        )
    ]
    count = await store_relations_duckdb(gateway, TENANT, relations, "mv", "pv")
    assert count == 1
    # Hot path (every key lands): ONE insert per write, no probe, no fetch.
    assert len(gateway.sql) == 2, f"expected one statement per write, got: {gateway.sql}"
    assert "INSERT INTO entities" in gateway.sql[0]
    assert "INSERT INTO relations" in gateway.sql[1]
