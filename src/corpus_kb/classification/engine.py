"""The stored-vector reader for the classification family (WP-3).

Same contract as ``topics/engine.read_stored_embeddings``: the fit
CONSUMES stored vectors and never calls an embedder. The read is
keyset-paginated in deterministic batches so a 100k-chunk tenant fits
inside a bounded working set (the WP-0 memory model), ordered by chunk
id so every build sees one stable sequence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.rag.vector_check import is_usable_vector
from corpus_kb.storage.dialect import DUCKDB
from corpus_kb.storage.gateway import SqlGateway, is_gateway
from corpus_kb.storage.tenant_conn import tenant_connection
from corpus_kb.utils.vector_parse import read_vector_array

__all__ = [
    "ZERO_VECTOR_REASON",
    "ZERO_VECTOR_REMEDY",
    "StoredVector",
    "read_stored_vectors",
    "usable_vector_count",
    "zero_vector_guard",
]

# Rows per read batch (20k halfvec(2560) rows is a bounded working set).
READ_BATCH = 20000

# The zero uuid sorts first, so COALESCE makes one query serve both the
# first batch and every keyset-continuation batch.
_UUID_FLOOR = "00000000-0000-0000-0000-000000000000"

# W8-4 shared guard strings: the reason names what failed, the remedy names
# one repair command (the search family's reembed remedy, verbatim).
ZERO_VECTOR_REASON = "No stored vector for this tenant is usable (missing, degraded, or all zero)."
ZERO_VECTOR_REMEDY = "Start Ollama, then run: corpus-kb ingest --reembed"

# The count probe behind the W8-4 guard. Same filters as the row read
# below (NOT NULL, not stamped degraded) plus migration 022's exact-zero
# test, so the count IS the W7 predicate translated to SQL. The literal
# is built per row from vector_dims, exactly like the migration's.
_COUNT_SQL = """
SELECT count(*) FROM chunks_vectors cv
WHERE cv.tenant_id = $1::uuid
  AND cv.embedding IS NOT NULL
  AND cv.degraded = FALSE
  AND l2_distance(
      cv.embedding::vector,
      ('[' || array_to_string(
          array_fill(0::float8, ARRAY[vector_dims(cv.embedding::vector)]), ','
      ) || ']')::vector
  ) > 0
"""

# The DuckDB twin of the probe (no l2_distance there): the same W7
# predicate, with the dialect's zero guard doing the all-zero test on
# the FLOAT[k] list (the L2 norm via the inner product, W0-verified).
_COUNT_SQL_DUCK = f"""
SELECT count(*) FROM chunks_vectors cv
WHERE cv.tenant_id = $1
  AND cv.embedding IS NOT NULL
  AND cv.degraded = FALSE
  AND {DUCKDB.zero_vector_guard("cv.embedding")}
"""

_VECTOR_QUERY = f"""
SELECT cv.chunk_id::text AS chunk_id, c.text, cv.embedding::text AS embedding
FROM chunks_vectors cv
JOIN chunks c ON c.chunk_id = cv.chunk_id AND c.tenant_id = cv.tenant_id
WHERE cv.tenant_id = $1::uuid
  AND cv.embedding IS NOT NULL
  AND cv.degraded = FALSE
  AND cv.chunk_id > COALESCE($2::uuid, '{_UUID_FLOOR}'::uuid)
ORDER BY cv.chunk_id
LIMIT $3
"""

# The DuckDB twin (same rows, same order): the FLOAT[] column crosses the
# driver as a list and numpy converts it directly, skipping the per-row
# 25 KB text cast and its re-parse (perf cut, 2026-12; values identical —
# both paths round the same stored floats to float32).
_VECTOR_QUERY_DUCK = f"""
SELECT cv.chunk_id::text AS chunk_id, c.text, cv.embedding AS embedding
FROM chunks_vectors cv
JOIN chunks c ON c.chunk_id = cv.chunk_id AND c.tenant_id = cv.tenant_id
WHERE cv.tenant_id = $1
  AND cv.embedding IS NOT NULL
  AND cv.degraded = FALSE
  AND cv.chunk_id > COALESCE($2, '{_UUID_FLOOR}')
ORDER BY cv.chunk_id
LIMIT $3
"""


@dataclass(frozen=True)
class StoredVector:
    """One chunk text plus its stored embedding (read-only view)."""

    chunk_id: str
    text: str
    vector: np.ndarray  # float32, the parsed halfvec


async def usable_vector_count(pg_pool: asyncpg.Pool | SqlGateway, tenant_id: str) -> int:
    """How many stored vectors pass the W7 predicate for one tenant.

    The cheap probe behind the shared guard: the ops that never read the
    vectors (active learning, the EECS section) ask this instead, so a
    degraded vector store answers honestly without a full read. Each
    backend counts with its own zero test: Postgres keeps the
    l2_distance form; DuckDB gets the dialect's L2-norm guard.
    """
    count_sql = _COUNT_SQL_DUCK if is_gateway(pg_pool) else _COUNT_SQL
    async with tenant_connection(pg_pool, tenant_id) as conn:
        count = await conn.fetchval(count_sql, tenant_id)
        return int(count or 0)


def zero_vector_guard(count: int) -> dict[str, str] | None:
    """The W8-4 guard: reason/remedy when NO stored vector is usable, else None.

    One guard serves ``classification_build``, ``active_learn_next``, and
    the EECS section of ``analyze_run``; ``is_usable_vector`` is the
    definition of usable, and this probe is its SQL translation.
    """
    if count > 0:
        return None
    return {"reason": ZERO_VECTOR_REASON, "remedy": ZERO_VECTOR_REMEDY}


async def read_stored_vectors(pg_pool: asyncpg.Pool, tenant_id: str) -> list[StoredVector]:
    """Read every embedded chunk for one tenant (tenant GUC, keyset batches).

    Stale rows (``embedding IS NULL``) are excluded: a NULL vector is not
    a classification signal. Degraded rows and zero vectors are excluded
    the same way (the ``degraded`` stamp in SQL, ``is_usable_vector`` in
    memory). Ordering is by chunk id, so the fit and the scored corpus
    stay deterministic across builds.
    """
    vectors: list[StoredVector] = []
    vector_query = _VECTOR_QUERY_DUCK if is_gateway(pg_pool) else _VECTOR_QUERY
    async with tenant_connection(pg_pool, tenant_id) as conn:
        last: str | None = None
        while True:
            rows = await conn.fetch(vector_query, tenant_id, last, READ_BATCH)
            for row in rows:
                # Postgres hands over halfvec text; DuckDB hands over the
                # FLOAT[] list itself — the parser takes both shapes, so
                # the list never pays a repr + re-parse round trip.
                vector = _parse_halfvec_text(row["embedding"])
                # Zero vectors fail is_usable_vector and drop like NULL rows do.
                # (No width test here: the halfvec column fixes the width.)
                if not is_usable_vector(vector):
                    continue
                vectors.append(
                    StoredVector(
                        chunk_id=str(row["chunk_id"]),
                        text=str(row["text"]),
                        vector=vector,
                    )
                )
            if len(rows) < READ_BATCH:
                return vectors
            last = str(rows[-1]["chunk_id"])


def _parse_halfvec_text(raw: object) -> np.ndarray:
    """Parse one stored embedding to float32 (the shared C-level reader).

    Postgres hands over pgvector text; DuckDB hands over the FLOAT[] list
    itself. Values and errors match the historical JSON read exactly —
    see ``utils.vector_parse`` for the wire-format contract.
    """
    arr = read_vector_array(raw, np.float32)
    if arr is None:
        return np.zeros(0, dtype=np.float32)
    return arr
