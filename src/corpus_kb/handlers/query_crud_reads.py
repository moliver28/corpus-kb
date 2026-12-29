"""Non-search CRUD reads (pure move out of ``query_crud.py``, 250-line rule).

``sql_query``, ``list_entities``, and ``verify_answer`` as module
functions; ``QueryHandler`` keeps its thin delegating methods so every
surface keeps its exact call shape. Logic is byte-identical to the
pre-split functions. ``search_similar`` and ``list_documents`` stay in
``query_crud.py``; ``search_context`` moved to ``query_context.py``,
where the context-proximity ORDER BY pin reads it.

The tenant-context and gateway notes in ``query_crud``'s module docstring
apply here unchanged (same acquire shape: gateway ``transaction`` scope or
:func:`storage.tenant_conn.tenant_connection`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.domain.models import (
    EntityResult,
    ListEntitiesQuery,
    SQLQuery,
    VerifyAnswerQuery,
    VerifyAnswerResult,
)
from corpus_kb.handlers.query_sql_guard import (
    refuse_non_read,
    refuse_unsafe_sql,
    refuse_writes_duckdb,
)
from corpus_kb.rag.judge import OllamaJudge
from corpus_kb.storage.gateway import SqlGateway, gateway_backend, is_gateway
from corpus_kb.storage.tenant_conn import tenant_connection
from corpus_kb.utils.json_safe import json_safe

_VERIFY_CHUNKS_SQL = "SELECT chunk_id, text FROM chunks WHERE tenant_id = $1 AND chunk_id = ANY($2)"
_VERIFY_CHUNKS_SQL_GATEWAY = (
    "SELECT chunk_id, text FROM chunks WHERE tenant_id = $1 AND chunk_id = ANY($2::VARCHAR[])"
)


async def sql_query(pool: asyncpg.Pool | SqlGateway, query: SQLQuery) -> list[dict[str, Any]]:
    """Execute a read-only SQL query (issue #349).

    The statement gate refuses a write, and a call with more than one
    statement, BEFORE any connection opens: the typed ``WriteRefusedError``
    reaches every surface with its one status/code/exit triple. The unsafe
    SQL gate refuses file/table functions and Postgres system relations
    (RED-A-01). The Postgres pool arm runs in a READ ONLY transaction, and
    refuses pg_read_file, lo_import, COPY, and system relations. The DuckDB
    gateway arm gets DuckDB's own parser verdict first, then turns off
    external file/network access on the gateway connection before the read.
    """
    refuse_non_read(query.sql)
    backend = "duckdb" if is_gateway(pool) and gateway_backend(pool) == "duckdb" else "postgres"
    refuse_unsafe_sql(query.sql, backend=backend)
    if is_gateway(pool):
        if gateway_backend(pool) == "duckdb":
            refuse_writes_duckdb(query.sql)
        async with pool.transaction(str(query.tenant_id)) as reader:
            if backend == "duckdb":
                from corpus_kb.storage.duckdb_gateway import DuckDbGateway

                assert isinstance(reader, DuckDbGateway)
                await reader.disable_external_access()
            rows = await reader.fetch(query.sql, *query.params.values())
        return [json_safe(dict(row)) for row in rows]
    async with tenant_connection(pool, str(query.tenant_id), readonly=True) as conn:
        rows = await conn.fetch(query.sql, *query.params.values())
        return [json_safe(dict(row)) for row in rows]


async def list_entities(
    pool: asyncpg.Pool | SqlGateway, query: ListEntitiesQuery
) -> list[EntityResult]:
    """List entities, optionally filtered by type."""
    if query.entity_type:
        sql = """
            SELECT entity_id, name, entity_type, metadata
            FROM entities
            WHERE tenant_id = $1 AND entity_type = $2
            ORDER BY name ASC
            LIMIT $3
            """
        args = (str(query.tenant_id), query.entity_type, query.limit)
    else:
        sql = """
            SELECT entity_id, name, entity_type, metadata
            FROM entities
            WHERE tenant_id = $1
            ORDER BY name ASC
            LIMIT $2
            """
        args = (str(query.tenant_id), query.limit)
    if is_gateway(pool):
        async with pool.transaction(str(query.tenant_id)) as reader:
            rows = await reader.fetch(sql, *args)
        return _entities(rows)
    async with tenant_connection(pool, str(query.tenant_id)) as conn:
        rows = await conn.fetch(sql, *args)
        return _entities(rows)


def _entities(rows: list[Any]) -> list[EntityResult]:
    return [
        EntityResult(
            entity_id=row["entity_id"],
            name=row["name"],
            entity_type=row["entity_type"],
            metadata=dict(row["metadata"]) if row["metadata"] else {},
        )
        for row in rows
    ]


async def verify_answer(
    pool: asyncpg.Pool | SqlGateway, *, judge: object | None, query: VerifyAnswerQuery
) -> VerifyAnswerResult:
    """Verify an LLM-generated answer's claims against cited chunks.

    W10: a wired judge whose decompose call failed no longer hides
    behind the abstain. The result carries the W10 handoff — the cited
    chunks are the units the caller can judge itself; verify-answer is
    the op that accepts the work again when the judge is warm.
    """
    from corpus_kb.contracts.handoff import build_handoff
    from corpus_kb.domain.models import ClaimVerdict

    def _abstain(handoff: dict[str, object] | None = None) -> VerifyAnswerResult:
        return VerifyAnswerResult(verdicts=[], groundedness=0.0, abstained=True, handoff=handoff)

    if not query.chunk_ids or judge is None:
        return _abstain()
    args = (str(query.tenant_id), [str(cid) for cid in query.chunk_ids])
    if is_gateway(pool):
        # The gateway arm carries the explicit array cast (DuckDB binds a
        # bare untyped ANY list loosely); Postgres keeps its shipped SQL.
        async with pool.transaction(str(query.tenant_id)) as reader:
            rows = await reader.fetch(_VERIFY_CHUNKS_SQL_GATEWAY, *args)
    else:
        async with tenant_connection(pool, str(query.tenant_id)) as conn:
            rows = await conn.fetch(_VERIFY_CHUNKS_SQL, *args)
    if not rows:
        return _abstain()
    cited_texts = [str(row["text"]) for row in rows]
    claims = cast("OllamaJudge", judge).decompose(query.answer)
    if not claims:
        seam_error = getattr(judge, "seam_error", None)
        if not seam_error:
            return _abstain()
        # The judge seam is dead (not a claim-free answer): hand off the
        # cited chunks as the units to judge by hand. The reason stays
        # static like its sibling reasons; the seam detail rides the logs.
        return _abstain(
            build_handoff(
                "verify_answer",
                "The groundedness judge could not run.",
                [
                    {"chunk_id": str(row.get("chunk_id", "")), "text": str(row.get("text", ""))}
                    for row in rows
                ],
                "verify_answer",
            )
        )
    verdicts: list[ClaimVerdict] = []
    for claim in claims:
        label, confidence = cast("OllamaJudge", judge).entail(claim, cited_texts)
        verdicts.append(
            ClaimVerdict(
                claim=claim,
                label=label,
                confidence=confidence,
                cited_chunk_ids=query.chunk_ids,
            )
        )
    entailed = sum(1 for v in verdicts if v.label == "entailed")
    return VerifyAnswerResult(
        verdicts=verdicts,
        groundedness=entailed / len(verdicts),
        abstained=False,
    )
