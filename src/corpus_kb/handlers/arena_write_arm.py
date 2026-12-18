"""The arena write arm: the ingest path's sink over the kernel writer.

The handlers-plane glue for the write side (latency pass Wave 1c): the
projection's vector batches and the ingest pipeline's vector rows land
in the memory-mapped delta BEFORE the table write, so a query served a
moment later already sees them (the catch-up closes any gap a crash or
a skipped sink leaves). ``chunks_vectors`` stays the source of truth —
a delta that leads the table is harmless (the provenance join filters
rows the table does not hold), and one that lags is repaired.

The sink never raises: an arena write failure costs freshness, never
ingest correctness. One sink per arena root is cached per process.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_files import arena_root, read_pointer
from corpus_kb.kernels.arena_writer import REJECT
from corpus_kb.kernels.arena_writers import writer_for, writer_fresh

logger = logging.getLogger(__name__)

_sinks: dict[str, ArenaWriteSink] = {}


class ArenaWriteSink:
    """One arena root's write sink: append batches, never raise."""

    def __init__(self, root: Path) -> None:
        self._root = root

    async def append(
        self, tenant_id: str, model: str, chunk_ids: list[str], vectors: list[list[float]]
    ) -> None:
        """Land one vector batch in the delta; failures log, never raise."""
        try:
            self._append(tenant_id, model, chunk_ids, vectors)
        except Exception as exc:
            logger.warning(
                "Arena write skipped; the catch-up repairs it: %s: %s",
                type(exc).__name__,
                exc,
            )

    def _append(
        self, tenant_id: str, model: str, chunk_ids: list[str], vectors: list[list[float]]
    ) -> None:
        if not chunk_ids or not vectors:
            return
        matrix = np.asarray(vectors, dtype=np.float32)
        if matrix.ndim != 2 or matrix.shape[0] != len(chunk_ids):
            return
        pointer = read_pointer(self._root, tenant_id)
        if pointer is not None and pointer.model != model:
            logger.info("Arena write skipped for a model-switching batch until re-derive.")
            return
        writer = (
            writer_fresh(self._root, tenant_id, model, matrix.shape[1])
            if pointer is None
            else writer_for(self._root, tenant_id, pointer)
        )
        landed = 0
        for chunk_id, vector in zip(chunk_ids, matrix, strict=True):
            if writer.absorb(chunk_id, vector) != REJECT:
                landed += 1
        writer.commit()
        logger.debug("Arena write: %d of %d vectors landed in the delta.", landed, len(chunk_ids))


def sink_for_root(root: Path) -> ArenaWriteSink:
    """The cached sink for one arena root."""
    key = str(root)
    if key not in _sinks:
        _sinks[key] = ArenaWriteSink(root)
    return _sinks[key]


def sink_for_gateway(gateway: Any) -> ArenaWriteSink | None:
    """The sink for a file-backed DuckDB gateway, else ``None``.

    A memory database or a pool kind without ``db_path`` has no arena
    root; the plain table write is the whole story there.
    """
    db_path = getattr(gateway, "db_path", None)
    root = arena_root(db_path) if db_path else None
    if root is None:
        return None
    return sink_for_root(root)


async def arena_write_for_vectors(
    gateway: Any, tenant_id: str, model: str, chunk_ids: list[str], vectors: list[list[float]]
) -> None:
    """The projection hook: land the batch, then the caller writes SQL."""
    sink = sink_for_gateway(gateway)
    if sink is not None:
        await sink.append(tenant_id, model, chunk_ids, vectors)


async def arena_write_for_rows(gateway: Any, tenant_id: str, rows: list[Any]) -> None:
    """The ingest-pipeline hook: usable vector rows land in the delta.

    The pipeline rows are ``VectorRow``-shaped (``embedding_raw`` holds
    the float list); a row without raw vectors cannot land.
    """
    sink = sink_for_gateway(gateway)
    if sink is None or not rows:
        return
    usable = [
        (str(row.chunk_id), row.embedding_raw)
        for row in rows
        if not row.degraded and row.embedding_raw is not None
    ]
    if not usable:
        return
    model = str(getattr(rows[0], "embedding_model", "") or "")
    await sink.append(tenant_id, model, [item[0] for item in usable], [item[1] for item in usable])
