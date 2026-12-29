"""Batched chunk-write SQL for the DuckDB path (perf-program W3-a).

The statements behind :func:`store_chunks_duckdb`:

- one existence probe per document (``chunk_index IN (...)``) replacing
  the per-chunk ``fetchrow`` round trips;
- the insert of every new chunk in one ``executemany`` call (the
  ``ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING`` identity of
  the per-row insert is kept verbatim; ``RETURNING`` is dropped — the
  probe already proved the row absent, so the in-memory id IS the stored
  id);
- the rewrite of every changed chunk in one set-based
  ``UPDATE ... FROM (VALUES ...)`` (same column set as the per-row
  UPDATE, including the ``superseded_at``/``tombstoned_at`` clears);
- :func:`rewrite_chunk_row`, the per-row escape branch for a repeated
  ``chunk_index`` (degenerate input that used to resolve through the
  loop's sequential probe-and-write visibility).

DuckDB binds numbered placeholders only when they run ``$1..$N``
contiguously in first-appearance order, so both builders generate the
placeholders with a running counter and slice rows so no statement
passes ``_MAX_PLACEHOLDERS`` bound values. The ``VALUES`` rows cast every
column explicitly (the alias source has no table context to infer types
from). Every statement rides the caller's open transaction scope.
"""

from __future__ import annotations

import json
from itertools import chain

from corpus_kb.storage.duckdb_support import _MAX_PLACEHOLDERS
from corpus_kb.storage.gateway import SqlGateway
from corpus_kb.tools.ingest_batch import _qa_context_param
from corpus_kb.utils.models import Chunk

_PROBE_SQL_HEAD = (
    "SELECT chunk_index, chunk_id, chunk_hash FROM chunks "
    "WHERE tenant_id = $1 AND doc_id = $2 AND chunk_index IN "
)
_PROBE_FIXED_PARAMS = 2

INSERT_MANY_SQL = """
    INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index,
        text, source_type, entity_name, heading_path, file_path,
        start_line, end_line, metadata, chunk_hash, source_timestamp,
        context_blurb, qa_context)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
    ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING
"""

INSERT_RETURNING_SQL = """
    INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index,
        text, source_type, entity_name, heading_path, file_path,
        start_line, end_line, metadata, chunk_hash, source_timestamp,
        context_blurb, qa_context)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
    ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING
    RETURNING chunk_id
"""

UPDATE_ROW_SQL = """
    UPDATE chunks SET text = $1, chunk_hash = $2, source_timestamp = $3,
        context_blurb = $4, metadata = $5, qa_context = $6,
        superseded_at = NULL, tombstoned_at = NULL
    WHERE chunk_id = $7
"""

_PROBE_ROW_SQL = (
    "SELECT chunk_id, chunk_hash FROM chunks "
    "WHERE tenant_id = $1 AND doc_id = $2 AND chunk_index = $3"
)

_UPDATE_VALUES_HEAD = (
    "UPDATE chunks SET text = v.text, chunk_hash = v.chunk_hash, "
    "source_timestamp = v.source_timestamp, context_blurb = v.context_blurb, "
    "metadata = v.metadata, qa_context = v.qa_context, "
    "superseded_at = NULL, tombstoned_at = NULL "
    "FROM (VALUES "
)
_UPDATE_VALUES_TAIL = (
    ") AS v(text, chunk_hash, source_timestamp, context_blurb, metadata, "
    "qa_context, chunk_id) "
    "WHERE chunks.chunk_id = v.chunk_id"
)
# One update row: text, chunk_hash, source_timestamp, context_blurb,
# metadata JSON, qa_context JSON, chunk_id — seven bound values.
_UPDATE_ROW_PARAMS = 7

# Probe slice: two fixed params plus the chunk_index list.
_PROBE_SLICE = _MAX_PLACEHOLDERS - _PROBE_FIXED_PARAMS


def effective_chunk_indexes(chunks: list[Chunk]) -> list[int]:
    """The stored chunk_index per chunk (``sibling_order`` or position)."""
    return [
        chunk.sibling_order if chunk.sibling_order is not None else count
        for count, chunk in enumerate(chunks)
    ]


async def probe_chunk_state(
    tx: SqlGateway, tenant_id: str, chunks: list[Chunk], indexes: list[int]
) -> dict[tuple[str, int], tuple[str, str]]:
    """Existing (doc_id, chunk_index) -> (chunk_id, chunk_hash), one SELECT per doc.

    Chunks are grouped by their own ``document_id`` (the per-row probe it
    replaces keyed on the same pair), and each group's index list is
    sliced so the statement stays inside the placeholder budget.
    """
    state: dict[tuple[str, int], tuple[str, str]] = {}
    by_doc: dict[str, list[int]] = {}
    for chunk, index in zip(chunks, indexes, strict=True):
        by_doc.setdefault(chunk.document_id, []).append(index)
    for doc_id, doc_indexes in by_doc.items():
        for start in range(0, len(doc_indexes), _PROBE_SLICE):
            batch = doc_indexes[start : start + _PROBE_SLICE]
            placeholders = ", ".join(
                f"${_PROBE_FIXED_PARAMS + offset}" for offset in range(1, len(batch) + 1)
            )
            rows = await tx.fetch(
                _PROBE_SQL_HEAD + "(" + placeholders + ")", tenant_id, doc_id, *batch
            )
            for row in rows:
                state[(doc_id, int(row["chunk_index"]))] = (
                    str(row["chunk_id"]),
                    str(row["chunk_hash"]),
                )
    return state


def chunk_insert_rows(
    tenant_id: str, chunks: list[Chunk], indexes: list[int]
) -> list[tuple[object, ...]]:
    """The executemany bind rows (same column order as the per-row insert)."""
    rows: list[tuple[object, ...]] = []
    for chunk, index in zip(chunks, indexes, strict=True):
        rows.append(
            (
                chunk.chunk_id,
                tenant_id,
                chunk.document_id,
                index,
                chunk.text,
                chunk.source_type,
                chunk.entity_name,
                json.dumps(chunk.heading_path) if chunk.heading_path else None,
                chunk.metadata.get("file_path") if chunk.metadata else None,
                chunk.start_line,
                chunk.end_line,
                json.dumps(chunk.metadata),
                chunk.chunk_hash,
                chunk.source_timestamp,
                chunk.context_blurb,
                _qa_context_param(chunk),
            )
        )
    return rows


async def update_chunks_values(tx: SqlGateway, rows: list[tuple[object, ...]]) -> None:
    """Rewrite changed chunks in one statement per slice.

    Each row binds (text, chunk_hash, source_timestamp, context_blurb,
    metadata JSON, chunk_id); the statement matches on ``chunk_id`` —
    the stored id the probe returned, so the rewrite lands on the exact
    row the per-row UPDATE used to pick.
    """
    if not rows:
        return
    per_statement = max(1, _MAX_PLACEHOLDERS // _UPDATE_ROW_PARAMS)
    for start in range(0, len(rows), per_statement):
        batch = rows[start : start + per_statement]
        row_sql = []
        for offset in range(len(batch)):
            base = 1 + offset * _UPDATE_ROW_PARAMS
            row_sql.append(
                f"(CAST(${base} AS VARCHAR), CAST(${base + 1} AS VARCHAR), "
                f"CAST(${base + 2} AS TIMESTAMPTZ), CAST(${base + 3} AS VARCHAR), "
                f"CAST(${base + 4} AS JSON), CAST(${base + 5} AS JSON), "
                f"CAST(${base + 6} AS VARCHAR))"
            )
        params = list(chain.from_iterable(batch))
        await tx.execute(_UPDATE_VALUES_HEAD + ", ".join(row_sql) + _UPDATE_VALUES_TAIL, *params)


async def rewrite_chunk_row(
    tx: SqlGateway, tenant_id: str, chunk: Chunk, chunk_index: int, needs_embedding: set[str]
) -> bool:
    """The per-row write branch for repeated chunk_index inputs.

    A document never hits this: every (doc_id, chunk_index) pair is
    unique, so the batched probe answers each chunk in one pass. A
    repeated pair used to resolve through the loop's sequential
    probe-and-write visibility (the first write lands, the repeat probes
    it and rewrites), so each repeat goes back through that exact
    per-row sequence inside the same scope. Returns True when an existing
    chunk row was rewritten (the FTS dirty signal).
    """
    existing = await tx.fetchrow(_PROBE_ROW_SQL, tenant_id, chunk.document_id, chunk_index)
    if existing is None:
        row = await tx.fetchrow(
            INSERT_RETURNING_SQL,
            chunk.chunk_id,
            tenant_id,
            chunk.document_id,
            chunk_index,
            chunk.text,
            chunk.source_type,
            chunk.entity_name,
            json.dumps(chunk.heading_path) if chunk.heading_path else None,
            chunk.metadata.get("file_path") if chunk.metadata else None,
            chunk.start_line,
            chunk.end_line,
            json.dumps(chunk.metadata),
            chunk.chunk_hash,
            chunk.source_timestamp,
            chunk.context_blurb,
            _qa_context_param(chunk),
        )
        if row is not None:
            needs_embedding.add(str(row["chunk_id"]))
        return False
    if existing["chunk_hash"] != chunk.chunk_hash:
        await tx.execute(
            UPDATE_ROW_SQL,
            chunk.text,
            chunk.chunk_hash,
            chunk.source_timestamp,
            chunk.context_blurb,
            json.dumps(chunk.metadata),
            _qa_context_param(chunk),
            existing["chunk_id"],
        )
        chunk.chunk_id = str(existing["chunk_id"])
        needs_embedding.add(str(existing["chunk_id"]))
        return True
    chunk.chunk_id = str(existing["chunk_id"])
    return False
