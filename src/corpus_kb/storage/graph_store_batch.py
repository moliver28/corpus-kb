"""Postgres graph batch-write bodies (perf W3-c, sibling of graph_store).

``PostgresGraphStore.batch_add_entities``/``batch_add_relations``
overrides live here because ``graph_store.py`` sits at its
``max_file_lines`` ceiling (size-ratchet momus F11); the functions bind
as methods on the store class. One unnest INSERT per batch, mirroring
``tools/ingest_batch``: the no-op ``DO UPDATE`` conflict arm keeps
RETURNING populated for stored keys, so every distinct key answers its
canonical id in one statement. The base defaults in ``graph_store.py``
stay per-item (MCP graph tools call the interface, not these).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from . import graph_batch_sql as batch_sql

if TYPE_CHECKING:
    from ..utils.models import Entity, Relation
    from .graph_store import PostgresGraphStore


async def pg_batch_add_entities(self: PostgresGraphStore, entities: list[Entity]) -> list[str]:
    """Dedup-insert entities in one statement; one id per input, in order."""
    if not entities:
        return []
    unique = batch_sql.unique_entities(entities)
    conn = await self._get_conn()
    try:
        rows = await conn.fetch(
            batch_sql.batch_entity_insert_sql("postgres"),
            [entity.entity_id for entity in unique],
            self._tenant_id,
            [entity.name for entity in unique],
            [entity.entity_type for entity in unique],
            [entity.source_document_id for entity in unique],
            [json.dumps(entity.metadata) for entity in unique],
        )
    finally:
        await self._release_conn(conn)
    canonical = {(str(row["name"]), str(row["entity_type"])): str(row["entity_id"]) for row in rows}
    return batch_sql.entity_id_map(entities, canonical)


async def pg_batch_add_relations(self: PostgresGraphStore, relations: list[Relation]) -> list[str]:
    """Insert relations in one statement; one id per input, in order.

    Provenance mirrors the loop: relation.extractor_id rides along, the
    model/prompt versions stay unset (add_relation is the direct
    graph-tool API path). NULL-chunk duplicates ride the statement
    (Postgres keeps NULLs distinct in-statement).
    """
    if not relations:
        return []
    keyed, null_first, null_dups = batch_sql.split_relations(relations)
    batch = keyed + null_first + [relations[index] for index in null_dups]
    conn = await self._get_conn()
    try:
        rows = await conn.fetch(
            batch_sql.batch_relation_insert_sql("postgres"),
            [relation.relation_id for relation in batch],
            self._tenant_id,
            [relation.source_entity_id for relation in batch],
            [relation.target_entity_id for relation in batch],
            [relation.relation_type for relation in batch],
            [relation.weight if relation.weight else 1.0 for relation in batch],
            [json.dumps(relation.metadata) for relation in batch],
            [relation.chunk_id for relation in batch],
            [relation.confidence for relation in batch],
            [relation.extractor_id for relation in batch],
            [None for _ in batch],
            [None for _ in batch],
        )
    finally:
        await self._release_conn(conn)
    canonical = {
        (
            str(row["source_entity_id"]),
            str(row["target_entity_id"]),
            str(row["relation_type"]),
            str(row["chunk_id"]),
        ): str(row["relation_id"])
        for row in rows
        if row["chunk_id"] is not None
    }
    return batch_sql.relation_id_map(relations, canonical)
