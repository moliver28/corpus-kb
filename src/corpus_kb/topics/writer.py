"""Postgres writes and reads for the topics layer (migration 026).

Tenant-scoped through ``storage.tenant_conn.tenant_connection`` — the
tables are RLS FORCED, so the tenant GUC lives inside the SAME
transaction as every statement (the shadow-writer house contract). A
build is a derived artifact: the write REPLACES the tenant's topic rows
wholesale (the ``ON DELETE CASCADE`` from ``chunk_topics`` clears the
old assignments with one statement).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.storage.gateway import Row
from corpus_kb.storage.store_utils import iso_or_none, parse_jsonb
from corpus_kb.storage.tenant_conn import tenant_connection


@dataclass(frozen=True)
class TopicRow:
    """One topic ready for storage (reduction already applied)."""

    topic_index: int
    label: str
    reduced_label: str | None
    size: int
    keywords: list[list[object]] = field(default_factory=list)
    params: dict[str, object] = field(default_factory=dict)


async def topics_tables_present(pg_pool: asyncpg.Pool) -> bool:
    """True when migration 026 has run (engine probe, no GUC)."""
    from corpus_kb.storage.schema_probe import tables_exist

    return await tables_exist(pg_pool, "topics")


async def write_build(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    topics: list[TopicRow],
    assignments: list[tuple[str, int, float]],
) -> dict[str, object]:
    """Replace the tenant's topic rows with this build (one transaction).

    Returns the written counts plus the model-index -> topic-id mapping
    the response envelope serializes.
    """
    id_by_index: dict[int, str] = {}
    # DuckDB checks a parent delete against the transaction SNAPSHOT: a
    # child delete in the same transaction does not clear it, and the
    # mirror has no ON DELETE CASCADE (DuckDB rejects the clause). Clear
    # the assignments in their own committed scope first; a read between
    # the scopes shows old topics with no assignments, and the next
    # build repairs any failure in the second scope.
    async with tenant_connection(pg_pool, tenant_id) as conn:
        await conn.execute("DELETE FROM chunk_topics WHERE tenant_id = $1", tenant_id)
    async with tenant_connection(pg_pool, tenant_id) as conn:
        await conn.execute("DELETE FROM topics WHERE tenant_id = $1", tenant_id)
        for topic in topics:
            topic_id = await conn.fetchval(
                """
                INSERT INTO topics (tenant_id, label, reduced_label, size, keywords, params)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb)
                RETURNING topic_id::text
                """,
                tenant_id,
                topic.label,
                topic.reduced_label,
                topic.size,
                json.dumps(topic.keywords),
                json.dumps(topic.params),
            )
            id_by_index[topic.topic_index] = str(topic_id)
        if assignments:
            await conn.executemany(
                """
                INSERT INTO chunk_topics (tenant_id, chunk_id, topic_id, probability)
                VALUES ($1, $2, $3::uuid, $4)
                ON CONFLICT (tenant_id, chunk_id) DO NOTHING
                """,
                [
                    (tenant_id, chunk_id, id_by_index[topic_index], probability)
                    for chunk_id, topic_index, probability in assignments
                ],
            )
    return {
        "topics_written": len(topics),
        "assignments_written": len(assignments),
        "topic_ids": id_by_index,
    }


async def read_topics(
    pg_pool: asyncpg.Pool, tenant_id: str, limit: int = 50
) -> list[dict[str, object]]:
    """The tenant's topics, largest first (tenant GUC; jsonb parsed)."""
    async with tenant_connection(pg_pool, tenant_id) as conn:
        rows = await conn.fetch(
            """
            SELECT topic_id::text AS topic_id, label, reduced_label, size,
                   keywords, params, created_at
            FROM topics
            WHERE tenant_id = $1
            ORDER BY size DESC, label
            LIMIT $2
            """,
            tenant_id,
            int(limit),
        )
    return [_row_to_dict(row) for row in rows]


def _row_to_dict(row: Row) -> dict[str, object]:
    """One topics row -> JSON-safe dict (jsonb parsed, timestamp ISO)."""
    return {
        "topic_id": str(row["topic_id"]),
        "label": row["label"],
        "reduced_label": row["reduced_label"],
        "size": int(row["size"]),
        "keywords": parse_jsonb(row["keywords"]),
        "params": parse_jsonb(row["params"]),
        "created_at": iso_or_none(row["created_at"]),
    }
