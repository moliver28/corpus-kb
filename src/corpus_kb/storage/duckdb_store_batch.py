"""DuckDB graph batch-write bodies (perf W3-c, sibling of duckdb_store).

``DuckDbGraphStore.batch_add_entities``/``batch_add_relations``
overrides live here because ``duckdb_store.py`` sits at its
``max_file_lines`` ceiling (size-ratchet momus F11) — the same split the
ingest store's batch bodies took in W3-a/W3-b. The functions take the
store instance and drive its own execution boundary (``_fetch``,
``transaction``, ``add_relation``), so locking and transaction
semantics stay the store's; they bind as methods on the store class.

DuckDB walls honored (the shared parity contract is graph_batch_sql):

- one INSERT statement cannot carry two rows of one key (the engine
  dedups in-statement), so duplicate NULL-chunk rows ride the per-item
  ``add_relation`` path, where each still lands as its own row;
- a stored row is fetched, never rewritten (the 1.5 UPDATE wall), so
  the keys the INSERT skipped answer through one batched fetch.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING

from . import graph_batch_sql as batch_sql

if TYPE_CHECKING:
    from ..utils.models import Entity, Relation
    from .duckdb_store import DuckDbGraphStore

# The skip fetches: keys the DO NOTHING INSERT passed over are already
# stored — read their canonical ids in one statement (only chunk-keyed
# relation keys can skip, so the join compares chunk_id by equality).
_ENTITY_FETCH_SQL = (
    "SELECT e.name, e.entity_type, e.entity_id::text AS entity_id FROM entities e"
    " JOIN (SELECT unnest($2::VARCHAR[]) AS name, unnest($3::VARCHAR[]) AS etype) p"
    " ON e.tenant_id = $1 AND e.name = p.name AND e.entity_type = p.etype"
)

_RELATION_FETCH_SQL = (
    "SELECT r.source_entity_id, r.target_entity_id, r.relation_type,"
    " r.chunk_id, r.relation_id::text AS relation_id FROM relations r"
    " JOIN (SELECT unnest($2::VARCHAR[]) AS src, unnest($3::VARCHAR[]) AS tgt,"
    " unnest($4::VARCHAR[]) AS rtype, unnest($5::VARCHAR[]) AS cid) p"
    " ON r.tenant_id = $1 AND r.source_entity_id = p.src"
    " AND r.target_entity_id = p.tgt AND r.relation_type = p.rtype"
    " AND r.chunk_id = p.cid"
)


async def duckdb_batch_add_entities(self: DuckDbGraphStore, entities: list[Entity]) -> list[str]:
    """Dedup-insert entities in one statement; one id per input, in order."""
    if not entities:
        return []
    unique = batch_sql.unique_entities(entities)
    async with self.transaction():
        canonical = await _insert_entities(self, unique)
    return batch_sql.entity_id_map(entities, canonical)


async def _insert_entities(
    store: DuckDbGraphStore, unique: list[Entity]
) -> dict[tuple[str, str], str]:
    """One INSERT, then one fetch for the keys it skipped (stored rows)."""
    rows = await store._fetch(
        batch_sql.batch_entity_insert_sql("duckdb"),
        [
            [entity.entity_id for entity in unique],
            store._tenant_id,
            [entity.name for entity in unique],
            [entity.entity_type for entity in unique],
            [entity.source_document_id for entity in unique],
            [json.dumps(entity.metadata) for entity in unique],
        ],
    )
    canonical = {(str(row["name"]), str(row["entity_type"])): str(row["entity_id"]) for row in rows}
    missing = [entity for entity in unique if batch_sql.entity_key(entity) not in canonical]
    if missing:
        rows = await store._fetch(
            _ENTITY_FETCH_SQL,
            [
                store._tenant_id,
                [entity.name for entity in missing],
                [entity.entity_type for entity in missing],
            ],
        )
        canonical.update(
            {(str(row["name"]), str(row["entity_type"])): str(row["entity_id"]) for row in rows}
        )
    return canonical


async def duckdb_batch_add_relations(
    self: DuckDbGraphStore, relations: list[Relation]
) -> list[str]:
    """Insert relations; one id per input, NULL-chunk rows all distinct."""
    if not relations:
        return []
    keyed, null_first, null_dups = batch_sql.split_relations(relations)
    async with self.transaction():
        canonical = await _insert_relations(self, keyed, null_first)
        results = batch_sql.relation_id_map(relations, canonical)
        # Duplicate NULL-chunk rows: DuckDB would collapse them inside one
        # statement, so they ride the per-item path — each lands as its
        # own row and answers its own id, the loop's contract.
        for index in null_dups:
            results[index] = await self.add_relation(relations[index])
    return results


def _relation_row_key(row: Mapping[str, object]) -> tuple[str, str, str, str]:
    """The unique key of one RETURNING/fetch relations row."""
    return (
        str(row["source_entity_id"]),
        str(row["target_entity_id"]),
        str(row["relation_type"]),
        str(row["chunk_id"]),
    )


async def _fetch_stored_relations(
    store: DuckDbGraphStore, missing: list[Relation]
) -> dict[tuple[str, str, str, str], str]:
    """Canonical ids for the keys the INSERT skipped (already stored)."""
    rows = await store._fetch(
        _RELATION_FETCH_SQL,
        [
            store._tenant_id,
            [relation.source_entity_id for relation in missing],
            [relation.target_entity_id for relation in missing],
            [relation.relation_type for relation in missing],
            [relation.chunk_id for relation in missing],
        ],
    )
    return {_relation_row_key(row): str(row["relation_id"]) for row in rows}


async def _insert_relations(
    store: DuckDbGraphStore,
    keyed: list[Relation],
    null_first: list[Relation],
) -> dict[tuple[str, str, str, str], str]:
    """One INSERT for the batch rows, then one fetch for skipped keys."""
    batch = keyed + null_first
    rows = await store._fetch(
        batch_sql.batch_relation_insert_sql("duckdb"),
        [
            [relation.relation_id for relation in batch],
            store._tenant_id,
            [relation.source_entity_id for relation in batch],
            [relation.target_entity_id for relation in batch],
            [relation.relation_type for relation in batch],
            [relation.weight if relation.weight else 1.0 for relation in batch],
            [json.dumps(relation.metadata) for relation in batch],
            [relation.chunk_id for relation in batch],
            [relation.confidence for relation in batch],
            [relation.extractor_id for relation in batch],
        ],
    )
    # NULL-chunk rows never skip (the unique index keeps NULLs apart), so
    # only chunk-keyed RETURNING rows enter the canonical map.
    canonical = {
        _relation_row_key(row): str(row["relation_id"])
        for row in rows
        if row["chunk_id"] is not None
    }
    missing = [relation for relation in keyed if batch_sql.relation_key(relation) not in canonical]
    if missing:
        canonical.update(await _fetch_stored_relations(store, missing))
    return canonical
