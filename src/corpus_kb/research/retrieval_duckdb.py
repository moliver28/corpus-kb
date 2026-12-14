"""DuckDB retrieval twins (storage portability program §13, sp-research-port).

The Postgres arms in ``research/retrieval_arms.py`` are byte-identical
legacy SQL and are pinned by file-scan (tests/test_query_determinism.py
counts the score ORDER BY clauses there), so this module carries the
DuckDB forms instead:

- DENSE: always the exact cosine scan (DuckDB has no ANN index; the U40
  relaxed-ordering shape — candidate set inside the CTE, exact ordering
  outside — is preserved).
- LEXICAL: the ``fts_main_<table>.match_bm25`` scalar macro over the
  managed research FTS indexes (``research/fts_duckdb.py``); NULL-score
  rows drop, ties break on the stable id ASC.
- FUSION: the in-process house RRF shared with Postgres (``retrieval._rrf``
  over the ``handlers/query_fusion.py`` port of migration 024 — the gateway
  rejects ``corpus.``-qualified SQL, and since W3-f Postgres fuses the same
  way in-process).

Every ordering repeats the total order fscore/score DESC, id ASC
(zero-drift rule 9).
"""

from __future__ import annotations

from typing import Any

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.projections.research._embed import _slice_normalize
from corpus_kb.research.retrieval import (
    _exchange_filters,
    _exchange_payload,
    _rrf,
    _Sql,
    _unit_filters,
    _unit_payload,
)
from corpus_kb.storage.dialect import sanitize_fts_query

# Dense arms probe the parallel 2560 plane (D5), then fall back to the
# 1024 plane for legacy rows; the probe literal rides as the compact
# varchar (vector_literal) plus the cast.
_DENSE_UNIT_SQL = """
                WITH candidate AS MATERIALIZED (
                    SELECT u.unit_id, u.doc_id, u.exchange_id, u.seq, u.text, u.role_in_exchange,
                           1 - array_cosine_distance(u.embedding, {vec}::FLOAT[1024]) AS score
                    FROM research_units u
                    JOIN documents d ON d.doc_id = u.doc_id
                    LEFT JOIN research_speakers s ON s.speaker_id = u.speaker_id
                    WHERE u.tenant_id = $1 AND d.project_id = $2
                      AND u.embedding IS NOT NULL
                      AND u.embedding <> '{zero}'::FLOAT[1024]{filters}
                )
                SELECT candidate.unit_id, candidate.doc_id, candidate.exchange_id,
                       candidate.seq, candidate.text, candidate.role_in_exchange,
                       candidate.score + 0 AS score
                FROM candidate
                ORDER BY candidate.score + 0 DESC, candidate.unit_id ASC
                LIMIT {limit}
                """

_DENSE_EXCHANGE_SQL = """
                WITH candidate AS MATERIALIZED (
                    SELECT e.exchange_id, e.doc_id, e.seq, coalesce(e.qa_text, '') AS text,
                           1 - array_cosine_distance(e.embedding, {vec}::FLOAT[1024]) AS score
                    FROM research_exchanges e
                    JOIN documents d ON d.doc_id = e.doc_id
                    WHERE e.tenant_id = $1 AND d.project_id = $2
                      AND e.embedding IS NOT NULL
                      AND e.embedding <> '{zero}'::FLOAT[1024]{filters}
                )
                SELECT candidate.exchange_id, candidate.doc_id, candidate.seq,
                       candidate.text, candidate.score + 0 AS score
                FROM candidate
                ORDER BY candidate.score + 0 DESC, candidate.exchange_id ASC
                LIMIT {limit}
                """

_FTS_UNIT_SQL = """
                SELECT scored.unit_id, scored.doc_id, scored.exchange_id, scored.seq,
                       scored.text, scored.role_in_exchange, scored.score
                FROM (
                    SELECT u.unit_id, u.doc_id, u.exchange_id, u.seq, u.text,
                           u.role_in_exchange,
                           fts_main_research_units.match_bm25(u.unit_id, {tsq}) AS score
                    FROM research_units u
                    JOIN documents d ON d.doc_id = u.doc_id
                    LEFT JOIN research_speakers s ON s.speaker_id = u.speaker_id
                    WHERE u.tenant_id = $1 AND d.project_id = $2{filters}
                ) scored
                WHERE scored.score IS NOT NULL
                ORDER BY scored.score DESC, scored.unit_id ASC
                LIMIT {limit}
                """

_FTS_EXCHANGE_SQL = """
                SELECT scored.exchange_id, scored.doc_id, scored.seq, scored.text,
                       scored.score
                FROM (
                    SELECT e.exchange_id, e.doc_id, e.seq, coalesce(e.qa_text, '') AS text,
                           fts_main_research_exchanges.match_bm25(e.exchange_id, {tsq}) AS score
                    FROM research_exchanges e
                    JOIN documents d ON d.doc_id = e.doc_id
                    WHERE e.tenant_id = $1 AND d.project_id = $2
                      AND coalesce(e.qa_text, '') <> ''{filters}
                ) scored
                WHERE scored.score IS NOT NULL
                ORDER BY scored.score DESC, scored.exchange_id ASC
                LIMIT {limit}
                """

_DENSE_UNIT_2560_SQL = _DENSE_UNIT_SQL.replace("u.embedding", "u.embedding_2560").replace(
    f"FLOAT[{RESEARCH_EMBEDDING_DIMENSIONS}]", f"FLOAT[{EMBEDDING_DIMENSIONS}]"
)
_DENSE_EXCHANGE_2560_SQL = _DENSE_EXCHANGE_SQL.replace("e.embedding", "e.embedding_2560").replace(
    f"FLOAT[{RESEARCH_EMBEDDING_DIMENSIONS}]", f"FLOAT[{EMBEDDING_DIMENSIONS}]"
)

assert f"FLOAT[{RESEARCH_EMBEDDING_DIMENSIONS}]" in _DENSE_UNIT_SQL
assert f"FLOAT[{RESEARCH_EMBEDDING_DIMENSIONS}]" in _DENSE_EXCHANGE_SQL
assert f"FLOAT[{EMBEDDING_DIMENSIONS}]" in _DENSE_UNIT_2560_SQL
assert f"FLOAT[{EMBEDDING_DIMENSIONS}]" in _DENSE_EXCHANGE_2560_SQL

_ZERO_LITERAL = "[" + ",".join(["0"] * RESEARCH_EMBEDDING_DIMENSIONS) + "]"
_ZERO_LITERAL_2560 = "[" + ",".join(["0"] * EMBEDDING_DIMENSIONS) + "]"


async def _fetch_dense_duck(
    conn: Any,
    query_vector: list[float],
    q: Any,
    depth: int,
    filter_fn: Any,
    payload_fn: Any,
    sql_1024: str,
    sql_2560: str,
) -> list[dict[str, Any]]:
    """Run DuckDB dense cosine scan on 2560 plane (falling back to 1024 if empty)."""
    from corpus_kb.storage.duckdb_support import vector_literal

    async def _run(template: str, vec_vals: list[float], zero: str) -> list[dict[str, Any]]:
        sql = _Sql(str(q.tenant_id), str(q.project_id))
        vec = sql.p(vector_literal(vec_vals))
        limit = sql.p(depth)
        filters = filter_fn(sql, q, duck=True)
        rows = await conn.fetch(
            template.format(vec=vec, limit=limit, filters=filters, zero=zero),
            *sql.values,
        )
        return [payload_fn(r) for r in rows]

    if len(query_vector) == EMBEDDING_DIMENSIONS:
        dense = await _run(sql_2560, query_vector, _ZERO_LITERAL_2560)
        if dense:
            return dense
        q_1024 = _slice_normalize(query_vector, RESEARCH_EMBEDDING_DIMENSIONS)
        return await _run(sql_1024, q_1024, _ZERO_LITERAL)
    return await _run(sql_1024, query_vector, _ZERO_LITERAL)

# Zero-vector guard (Wave 7): a zero embedding fails is_usable_vector, so
# the dense arms exclude it like a NULL row (DuckDB array equality on the
# FLOAT[k] column; array_cosine_distance scores a zero vector as a real 2.0).
_ZERO_LITERAL = "[" + ",".join(["0"] * RESEARCH_EMBEDDING_DIMENSIONS) + "]"


async def unit_arms_duck(
    conn: Any, query_vector: list[float] | None, q: Any, depth: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """DuckDB dense + lexical arms over research_units (see module docstring)."""
    dense: list[dict[str, Any]] = (
        await _fetch_dense_duck(
            conn,
            query_vector,
            q,
            depth,
            _unit_filters,
            _unit_payload,
            _DENSE_UNIT_SQL,
            _DENSE_UNIT_2560_SQL,
        )
        if query_vector is not None
        else []
    )

    sql = _Sql(str(q.tenant_id), str(q.project_id))
    tsq = sql.p(sanitize_fts_query(q.query))
    limit = sql.p(depth)
    filters = _unit_filters(sql, q, duck=True)
    rows = await conn.fetch(
        _FTS_UNIT_SQL.format(tsq=tsq, limit=limit, filters=filters), *sql.values
    )
    return dense, [_unit_payload(r) for r in rows]


async def exchange_arms_duck(
    conn: Any, query_vector: list[float] | None, q: Any, depth: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """DuckDB dense + lexical arms over research_exchanges."""
    dense: list[dict[str, Any]] = (
        await _fetch_dense_duck(
            conn,
            query_vector,
            q,
            depth,
            _exchange_filters,
            _exchange_payload,
            _DENSE_EXCHANGE_SQL,
            _DENSE_EXCHANGE_2560_SQL,
        )
        if query_vector is not None
        else []
    )

    sql = _Sql(str(q.tenant_id), str(q.project_id))
    tsq = sql.p(sanitize_fts_query(q.query))
    limit = sql.p(depth)
    filters = _exchange_filters(sql, q, duck=True)
    rows = await conn.fetch(
        _FTS_EXCHANGE_SQL.format(tsq=tsq, limit=limit, filters=filters), *sql.values
    )
    return dense, [_exchange_payload(r) for r in rows]


def rrf_pure(
    dense: list[dict[str, Any]], lexical: list[dict[str, Any]], depth: int, rrf_k: int
) -> list[dict[str, Any]]:
    """The fusion twin name, kept for its callers and pins (migration-024 order).

    Since W3-f both engines share ONE in-process fusion — ``retrieval._rrf``
    (the pure ``handlers/query_fusion.rrf_fuse`` port with the one-pass
    metadata re-attach). This twin delegates, so the DuckDB path and the
    Postgres path cannot drift.
    """
    return _rrf(dense, lexical, depth, rrf_k)
