"""Shared unit/exchange retrieval arm builder (issue 232; portability §13).

One arm builder (:func:`_child_arms`) serves both retrieval grains — the
unit grain (``research_units``) and the exchange grain
(``research_exchanges``). The per-grain SQL pieces (aliases, joins, select
lists, FTS text expression, filter fragments) come from
``research/retrieval_filters.py``; this module builds the dense and FTS
SQL around them. The generated SQL keeps the former shape: ``$1`` tenant,
``$2`` project, filters ``$3+``, then the query vector and the candidate
limit. Row shaping (``_child_payload``, ``_children_from_fused``) lives
here too — the write side of the child-row contract.

The DuckDB twins live in ``research/retrieval_duckdb.py`` (no pgvector,
no SQL fusion); this module dispatches to them on the ``duck`` flag.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID, uuid5

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.projections.research._embed import _slice_normalize
from corpus_kb.research.citations import _Child
from corpus_kb.research.conn import SqlConn
from corpus_kb.research.lexical_arm import tsquery_expression
from corpus_kb.research.retrieval_filters import (
    _EXCHANGE_GRAIN,
    _UNIT_GRAIN,
    ResearchQuery,
    _Grain,
    _row_filters,
    _Sql,
)
from corpus_kb.research.retrieval_settings import (
    DEFAULT_EXACT_FILTER_SELECTIVITY_THRESHOLD,
    SelectivityReader,
    estimate_selectivity,
    should_use_exact_scan,
)

_HALFVEC = f"::halfvec({RESEARCH_EMBEDDING_DIMENSIONS})"
_HALFVEC_2560 = f"::halfvec({EMBEDDING_DIMENSIONS})"
_ZERO_LITERAL = "[" + ",".join(["0"] * RESEARCH_EMBEDDING_DIMENSIONS) + "]"
_ZERO_LITERAL_2560 = "[" + ",".join(["0"] * EMBEDDING_DIMENSIONS) + "]"

_COUNT_SQL = """
SELECT count(*)::float8 AS total,
       count(*) FILTER (WHERE TRUE {filters})::float8 AS matched
FROM {table}
{joins}
WHERE {al}.tenant_id = $1 AND d.project_id = $2 AND {emb_col} IS NOT NULL
  AND l2_distance({emb_col}::vector, '{zero}'::vector) > 0
"""

# Identity of a retrieval child: uuid5 over a fixed namespace, so chunk ids
# are stable across runs (zero-drift rule 9).
_RRF_NAMESPACE = UUID("6f6f6f6f-6f6f-6f6f-6f6f-6f6f6f6f6f6f")


def _child_uuid(key: str) -> str:
    return str(uuid5(_RRF_NAMESPACE, f"corpus-research:{key}"))


async def _dense_pg_plane(
    conn: SqlConn,
    query_vector: list[float],
    q: ResearchQuery,
    depth: int,
    grain: _Grain,
    exact_threshold: float,
    use_2560: bool,
) -> list[dict[str, Any]]:
    """Run one Postgres dense arm on either the 2560 or 1024 vector plane."""
    dense_sql = _Sql(str(q.tenant_id), str(q.project_id))
    filters = _row_filters(dense_sql, q, grain)
    vec = dense_sql.p(str(query_vector))
    limit = dense_sql.p(depth)
    emb_col = grain.embedding_2560 if use_2560 else grain.embedding
    emb_expr = emb_col if use_2560 else f"{emb_col}{_HALFVEC}"
    vec_cast = _HALFVEC_2560 if use_2560 else _HALFVEC
    zero_lit = _ZERO_LITERAL_2560 if use_2560 else _ZERO_LITERAL
    selectivity = (
        await estimate_selectivity(
            cast(SelectivityReader, conn),
            _COUNT_SQL.format(
                al=grain.alias,
                emb_col=emb_col,
                zero=zero_lit,
                filters=filters,
                joins=grain.joins,
                table=grain.table,
            ),
            list(dense_sql.values),
        )
        if filters
        else None
    )
    exact = should_use_exact_scan(bool(filters), selectivity, exact_threshold)
    inner = "" if exact else f"ORDER BY {emb_expr} <=> {vec}{vec_cast}\nLIMIT {limit}"
    outer = f"LIMIT {limit}" if exact else ""
    rows = await conn.fetch(
        f"""
        WITH candidate AS MATERIALIZED (
            SELECT {grain.cols},
                   1 - ({emb_expr} <=> {vec}{vec_cast}) AS score
            FROM {grain.table}
            {grain.joins}
            WHERE {grain.alias}.tenant_id = $1 AND d.project_id = $2
              AND {emb_col} IS NOT NULL
              AND l2_distance({emb_col}::vector, '{zero_lit}'::vector) > 0{filters}
            {inner}
        )
        SELECT {grain.outer_cols},
               candidate.score + 0 AS score
        FROM candidate
        ORDER BY candidate.score + 0 DESC, candidate.{grain.row_id} ASC
        {outer}
        """,
        *dense_sql.values,
    )
    return [_child_payload(r, grain) for r in rows]


async def _child_arms(
    conn: SqlConn,
    query_vector: list[float] | None,
    q: ResearchQuery,
    depth: int,
    grain: _Grain,
    exact_threshold: float = DEFAULT_EXACT_FILTER_SELECTIVITY_THRESHOLD,
    duck: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dense + FTS arms for one grain — the ONE unit/exchange builder."""
    if duck:
        from corpus_kb.research.retrieval_duckdb import exchange_arms_duck, unit_arms_duck

        duck_arms = unit_arms_duck if grain is _UNIT_GRAIN else exchange_arms_duck
        return await duck_arms(conn, query_vector, q, depth)
    dense: list[dict[str, Any]] = []
    if query_vector is not None:
        if len(query_vector) == EMBEDDING_DIMENSIONS:
            dense = await _dense_pg_plane(
                conn, query_vector, q, depth, grain, exact_threshold, True
            )
            if not dense:
                q_1024 = _slice_normalize(query_vector, RESEARCH_EMBEDDING_DIMENSIONS)
                dense = await _dense_pg_plane(conn, q_1024, q, depth, grain, exact_threshold, False)
        else:
            dense = await _dense_pg_plane(
                conn, query_vector, q, depth, grain, exact_threshold, False
            )

    fts_sql = _Sql(str(q.tenant_id), str(q.project_id))
    fts_filters = _row_filters(fts_sql, q, grain)
    tsq = fts_sql.p(q.query)
    tsq_expr = tsquery_expression(q.lexical_arm, tsq)
    limit = fts_sql.p(depth)
    rows = await conn.fetch(
        f"""
        SELECT {grain.cols},
               ts_rank(to_tsvector('english', {grain.text_expr}),
                       {tsq_expr}) AS score
        FROM {grain.table}
        {grain.joins}
        WHERE {grain.alias}.tenant_id = $1 AND d.project_id = $2{grain.fts_guard}{fts_filters}
          AND to_tsvector('english', {grain.text_expr}) @@ {tsq_expr}
        ORDER BY score DESC, {grain.alias}.{grain.row_id} ASC
        LIMIT {limit}
        """,
        *fts_sql.values,
    )
    return dense, [_child_payload(r, grain) for r in rows]


async def _unit_arms(
    conn: SqlConn,
    query_vector: list[float] | None,
    q: ResearchQuery,
    depth: int,
    exact_threshold: float = DEFAULT_EXACT_FILTER_SELECTIVITY_THRESHOLD,
    duck: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Unit-grain arms (see :func:`_child_arms`)."""
    return await _child_arms(conn, query_vector, q, depth, _UNIT_GRAIN, exact_threshold, duck)


async def _exchange_arms(
    conn: SqlConn,
    query_vector: list[float] | None,
    q: ResearchQuery,
    depth: int,
    exact_threshold: float = DEFAULT_EXACT_FILTER_SELECTIVITY_THRESHOLD,
    duck: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Exchange-grain arms (see :func:`_child_arms`)."""
    return await _child_arms(conn, query_vector, q, depth, _EXCHANGE_GRAIN, exact_threshold, duck)


def _child_payload(row: Mapping[str, Any], grain: _Grain) -> dict[str, Any]:
    """One arm row mapped to the fused-child shape (shared by both grains)."""
    rid = int(row[grain.row_id])
    return {
        "chunk_id": _child_uuid(f"{grain.key}:{rid}"),
        "text": str(row["text"]),
        "source": "",
        "doc_id": str(row["doc_id"]),
        "score": float(row["score"]),
        "_key": f"{grain.key}:{rid}",
        "_kind": grain.kind(row),
        "_unit_id": grain.unit_of(rid, row),
        "_exchange_id": grain.exchange_of(rid, row),
        "_seq": int(row["seq"]),
        "_doc_id": str(row["doc_id"]),
    }


def _unit_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Unit-grain payload (the DuckDB twin binds this name)."""
    return _child_payload(row, _UNIT_GRAIN)


def _exchange_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Exchange-grain payload (same binding as _unit_payload)."""
    return _child_payload(row, _EXCHANGE_GRAIN)


def _children_from_fused(fused: list[dict[str, Any]]) -> list[_Child]:
    """Fused child rows back to :class:`_Child` (inverse of _child_payload)."""
    children: list[_Child] = []
    for row in fused:
        if "_key" not in row:
            continue
        children.append(
            _Child(
                key=str(row["_key"]),
                kind=str(row.get("_kind", "")),
                doc_id=str(row.get("_doc_id", row["doc_id"])),
                unit_id=row.get("_unit_id"),
                exchange_id=row.get("_exchange_id"),
                seq=int(row.get("_seq", 0)),
                text=str(row["text"]),
                score=float(row["score"]),
            )
        )
    return children
