"""Shared graph batch-write SQL and loop-parity helpers (perf W3-c).

Invariant 10 of the storage-portability program (graph row-shape parity
PG<->DuckDB via a shared renderer) covers the batch writes too: one
module renders the batch INSERT statements for both engines and owns the
dedup keys, the first-wins resolution and the per-input id order, so the
stores cannot drift.

Per-engine divergence stays explicit (the dialect.py rule: a
whole-statement divergence stays a rendered twin):

- Postgres mirrors ``tools/ingest_batch``: a ``FROM unnest(...)`` array
  list and the no-op ``DO UPDATE`` conflict arm, so RETURNING answers
  every distinct key (stored or fresh) in one statement.
- DuckDB mirrors ``ingest_store_entrel``: SELECT-list ``unnest`` casts
  and ``DO NOTHING`` — a stored row is fetched, never rewritten (the
  DuckDB 1.5 UPDATE wall). The DuckDB skip fetches live beside the
  orchestration in ``duckdb_store_batch``.

Loop parity (what ``batch_add_*`` must preserve; the base defaults in
``graph_store.py`` stay per-item):

- entities dedupe on ``(name, entity_type)``, first occurrence wins;
- chunk-keyed relations dedupe on ``(source, target, type, chunk_id)``,
  first occurrence wins;
- NULL-chunk relations never collide with stored rows (the unique index
  treats NULLs as distinct), but DuckDB dedups equal keys inside ONE
  statement — so the first row of each NULL key rides the batch and the
  duplicates ride the per-item path (each still lands as its own row;
  Postgres has no in-statement NULL dedup and takes them all);
- a skipped key answers the STORED id; a key even the fetch cannot see
  falls back to the input id (the loop's final fallback).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.errors import ConfigError

from .dialect import DUCKDB_BACKEND, POSTGRES_BACKEND

if TYPE_CHECKING:
    from ..utils.models import Entity, Relation

EntityKey = tuple[str, str]
RelationKey = tuple[str, str, str, str]

_ENTITY_INSERT_POSTGRES = """
    INSERT INTO entities (entity_id, tenant_id, name, entity_type,
        source_document_id, metadata)
    SELECT eids, $2, names, types, docs, meta
    FROM unnest($1::uuid[], $3::text[], $4::text[], $5::uuid[], $6::jsonb[])
        AS t(eids, names, types, docs, meta)
    ON CONFLICT (tenant_id, name, entity_type) DO UPDATE
        SET entity_id = entities.entity_id
    RETURNING entity_id, name, entity_type
"""

_ENTITY_INSERT_DUCKDB = """
    INSERT INTO entities (entity_id, tenant_id, name, entity_type,
        source_document_id, metadata)
    SELECT unnest($1::VARCHAR[]), $2, unnest($3::VARCHAR[]),
        unnest($4::VARCHAR[]), unnest($5::VARCHAR[]), unnest($6::JSON[])
    ON CONFLICT (tenant_id, name, entity_type) DO NOTHING
    RETURNING entity_id, name, entity_type
"""

_RELATION_INSERT_POSTGRES = """
    INSERT INTO relations (relation_id, tenant_id, source_entity_id,
        target_entity_id, relation_type, weight, metadata, chunk_id,
        confidence, extractor_id, model_version, prompt_version)
    SELECT rids, $2, srcs, tgts, rtypes, weights, meta, cids, confs,
        extractors, model_versions, prompt_versions
    FROM unnest($1::uuid[], $3::uuid[], $4::uuid[], $5::text[], $6::float8[],
        $7::jsonb[], $8::uuid[], $9::float8[], $10::text[], $11::text[],
        $12::text[])
        AS t(rids, srcs, tgts, rtypes, weights, meta, cids, confs,
             extractors, model_versions, prompt_versions)
    ON CONFLICT (tenant_id, source_entity_id, target_entity_id,
        relation_type, chunk_id) DO UPDATE
        SET relation_id = relations.relation_id
    RETURNING relation_id, source_entity_id, target_entity_id,
        relation_type, chunk_id
"""

_RELATION_INSERT_DUCKDB = """
    INSERT INTO relations (relation_id, tenant_id, source_entity_id,
        target_entity_id, relation_type, weight, metadata,
        chunk_id, confidence, extractor_id)
    SELECT unnest($1::VARCHAR[]), $2, unnest($3::VARCHAR[]),
        unnest($4::VARCHAR[]), unnest($5::VARCHAR[]), unnest($6::DOUBLE[]),
        unnest($7::JSON[]), unnest($8::VARCHAR[]), unnest($9::DOUBLE[]),
        unnest($10::VARCHAR[])
    ON CONFLICT (tenant_id, source_entity_id, target_entity_id,
        relation_type, chunk_id) DO NOTHING
    RETURNING relation_id, source_entity_id, target_entity_id,
        relation_type, chunk_id
"""


def batch_entity_insert_sql(engine: str) -> str:
    """Render the set-based entities INSERT for one engine."""
    if engine == POSTGRES_BACKEND:
        return _ENTITY_INSERT_POSTGRES
    if engine == DUCKDB_BACKEND:
        return _ENTITY_INSERT_DUCKDB
    raise ConfigError(f"Unknown graph batch engine: {engine}. Use postgres or duckdb.")


def batch_relation_insert_sql(engine: str) -> str:
    """Render the set-based relations INSERT for one engine."""
    if engine == POSTGRES_BACKEND:
        return _RELATION_INSERT_POSTGRES
    if engine == DUCKDB_BACKEND:
        return _RELATION_INSERT_DUCKDB
    raise ConfigError(f"Unknown graph batch engine: {engine}. Use postgres or duckdb.")


def entity_key(entity: Entity) -> EntityKey:
    """The entities unique key (tenant_id is store-scoped)."""
    return (entity.name, entity.entity_type)


def relation_key(relation: Relation) -> RelationKey:
    """The relations unique key (callers never dedupe NULL-chunk rows)."""
    return (
        relation.source_entity_id,
        relation.target_entity_id,
        relation.relation_type,
        str(relation.chunk_id),
    )


def unique_entities(entities: list[Entity]) -> list[Entity]:
    """First occurrence per (name, entity_type), input order kept."""
    first: dict[EntityKey, Entity] = {}
    for entity in entities:
        first.setdefault(entity_key(entity), entity)
    return list(first.values())


def split_relations(
    relations: list[Relation],
) -> tuple[list[Relation], list[Relation], list[int]]:
    """Partition a relation batch for the set-based insert.

    Returns ``(chunk-keyed uniques, first NULL-chunk rows, duplicate
    NULL-chunk input indices)``. Chunk-keyed rows dedupe on the unique
    key, first occurrence wins. NULL-chunk rows never collide with
    stored rows, but DuckDB dedups equal keys inside one statement: the
    first row of each NULL key rides the batch, the duplicates ride the
    per-item path. Postgres has no in-statement NULL dedup and takes
    the duplicates in the statement too.
    """
    keyed_first: dict[RelationKey, Relation] = {}
    null_first: dict[tuple[str, str, str], Relation] = {}
    duplicates: list[int] = []
    for index, relation in enumerate(relations):
        if relation.chunk_id is not None:
            keyed_first.setdefault(relation_key(relation), relation)
            continue
        null_key = (
            relation.source_entity_id,
            relation.target_entity_id,
            relation.relation_type,
        )
        if null_key in null_first:
            duplicates.append(index)
        else:
            null_first[null_key] = relation
    return list(keyed_first.values()), list(null_first.values()), duplicates


def entity_id_map(entities: list[Entity], canonical: dict[EntityKey, str]) -> list[str]:
    """One id per input entity, input order: the stored id, else its own."""
    return [canonical.get(entity_key(entity), entity.entity_id) for entity in entities]


def relation_id_map(relations: list[Relation], canonical: dict[RelationKey, str]) -> list[str]:
    """One id per input relation, input order.

    NULL-chunk rows always land, so they answer their own id without a
    lookup. Chunk-keyed rows answer the stored id when the INSERT
    skipped them, else their own.
    """
    return [
        relation.relation_id
        if relation.chunk_id is None
        else canonical.get(relation_key(relation), relation.relation_id)
        for relation in relations
    ]
