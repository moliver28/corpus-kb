"""DuckDB entity/relation write bodies for the ingest store (W3-b batch).

The DuckDB entity and relation writes moved here from ``PostgresIngestStore``
(the same split the chunk/vector bodies took into ``ingest_store_chunks``).
The per-row loop becomes ONE ``INSERT .. SELECT unnest .. RETURNING``
statement per write inside ONE transaction scope — the DuckDB twin of the
Postgres ``ingest_batch`` array arms (W3-b). A measured driver note: the
``executemany`` shape was tried first and timed the same as the loop
(duckdb-python executes one driver call per tuple), while the single
statement inserts the same 500 rows 2.4x faster, so the batch rides one
statement instead.

Row-for-row semantics stay:

* inputs dedupe by conflict key and the FIRST occurrence wins (the loop
  stored the first row of a key and mapped the rest to it); NULL-chunk
  relations never dedupe, because the unique index treats NULLs as
  distinct and such rows land every time;
* RETURNING answers the keys that LANDED, so the fresh rows keep the
  caller's own ids and the relation count is exact;
* a key the INSERT skipped (already stored) is FETCHED in one batched
  SELECT and never rewritten — relations reference entities and a DuckDB
  UPDATE rewrites the row (the FK wall). A key even the fetch cannot
  find maps no extraction id, exactly like the old loop.
"""

from __future__ import annotations

import json

from ..storage.gateway import SqlGateway
from ..utils.models import Entity, Relation
from .ingest_batch import entity_persisted_metadata

_ENTITY_INSERT_SQL = """
    INSERT INTO entities (entity_id, tenant_id, name, entity_type,
        source_document_id, metadata)
    SELECT unnest($1::VARCHAR[]), $2, unnest($3::VARCHAR[]),
        unnest($4::VARCHAR[]), unnest($5::VARCHAR[]), unnest($6::JSON[])
    ON CONFLICT (tenant_id, name, entity_type) DO NOTHING
    RETURNING entity_id, name, entity_type
"""

_ENTITY_FETCH_BATCH_SQL = (
    "SELECT e.name, e.entity_type, e.entity_id::text AS entity_id FROM entities e"
    " JOIN (SELECT unnest($2::VARCHAR[]) AS name, unnest($3::VARCHAR[]) AS etype) p"
    " ON e.tenant_id = $1 AND e.name = p.name AND e.entity_type = p.etype"
)

_RELATION_INSERT_SQL = """
    INSERT INTO relations (relation_id, tenant_id, source_entity_id,
        target_entity_id, relation_type, weight, metadata,
        chunk_id, confidence, extractor_id, model_version, prompt_version)
    SELECT unnest($1::VARCHAR[]), $2, unnest($3::VARCHAR[]),
        unnest($4::VARCHAR[]), unnest($5::VARCHAR[]), unnest($6::DOUBLE[]),
        unnest($7::JSON[]), unnest($8::VARCHAR[]), unnest($9::DOUBLE[]),
        unnest($10::VARCHAR[]), unnest($11::VARCHAR[]), unnest($12::VARCHAR[])
    ON CONFLICT (tenant_id, source_entity_id, target_entity_id,
        relation_type, chunk_id) DO NOTHING
    RETURNING relation_id
"""


async def store_entities_duckdb(
    gateway: SqlGateway, tenant_id: str, entities: list[Entity]
) -> dict[str, str]:
    """Dedup-insert entities on DuckDB. Returns ``{extraction_id: canonical_id}``.

    Same contract as the Postgres ``ingest_batch.upsert_entities`` arm: the
    stored (canonical) id wins, so relations never point at an
    extraction-time id.
    """
    first: dict[tuple[str, str], Entity] = {}
    for entity in entities:
        first.setdefault((entity.name, entity.entity_type), entity)
    unique = list(first.values())
    canonical: dict[tuple[str, str], str] = {}
    async with gateway.transaction(tenant_id) as tx:
        landed = await tx.fetch(
            _ENTITY_INSERT_SQL,
            [entity.entity_id for entity in unique],
            tenant_id,
            [entity.name for entity in unique],
            [entity.entity_type for entity in unique],
            [entity.source_document_id for entity in unique],
            [entity_persisted_metadata(entity) for entity in unique],
        )
        canonical = {
            (str(row["name"]), str(row["entity_type"])): str(row["entity_id"]) for row in landed
        }
        # Keys the INSERT skipped are already stored: fetch their canonical
        # ids in one batched SELECT. The stored row is never rewritten.
        missing = [
            entity for entity in unique if (entity.name, entity.entity_type) not in canonical
        ]
        if missing:
            rows = await tx.fetch(
                _ENTITY_FETCH_BATCH_SQL,
                tenant_id,
                [entity.name for entity in missing],
                [entity.entity_type for entity in missing],
            )
            canonical.update(
                {(str(row["name"]), str(row["entity_type"])): str(row["entity_id"]) for row in rows}
            )
    id_map: dict[str, str] = {}
    for entity in entities:
        stored_id = canonical.get((entity.name, entity.entity_type))
        if stored_id is not None:
            id_map[entity.entity_id] = stored_id
    return id_map


async def store_relations_duckdb(
    gateway: SqlGateway,
    tenant_id: str,
    relations: list[Relation],
    model_version: str | None,
    prompt_version: str | None,
) -> int:
    """Insert relations on DuckDB. Returns the exact count that landed."""
    # Non-NULL keys dedupe (the loop's first row landed, the rest no-oped);
    # NULL chunk_id keys stay distinct, so every such row rides the batch.
    first: dict[tuple[str, str, str, str], Relation] = {}
    null_chunk: list[Relation] = []
    for relation in relations:
        if relation.chunk_id is None:
            null_chunk.append(relation)
        else:
            first.setdefault(
                (
                    relation.source_entity_id,
                    relation.target_entity_id,
                    relation.relation_type,
                    relation.chunk_id,
                ),
                relation,
            )
    batch = list(first.values()) + null_chunk
    async with gateway.transaction(tenant_id) as tx:
        landed = await tx.fetch(
            _RELATION_INSERT_SQL,
            [relation.relation_id for relation in batch],
            tenant_id,
            [relation.source_entity_id for relation in batch],
            [relation.target_entity_id for relation in batch],
            [relation.relation_type for relation in batch],
            [relation.weight if relation.weight else 1.0 for relation in batch],
            [json.dumps(relation.metadata) for relation in batch],
            [relation.chunk_id for relation in batch],
            [relation.confidence for relation in batch],
            [relation.extractor_id for relation in batch],
            [model_version for _ in batch],
            [prompt_version for _ in batch],
        )
    return len(landed)
