"""The arena vector arm: the DuckDB lane's dense arm over the kernel plane.

``ArenaDuckDbSearchBackend`` subclasses the SQL backend (storage owns the
SQL arm unchanged — the file is at its line ceiling, and the subclass is
the injection seam the layering rule names: handlers build the kernel
composition, storage never imports kernels). When the arena can serve —
no filters, ``exclude_degraded`` on, a non-zero query embedding, and a
fresh derived index — the read is one BLAS product plus argpartition and
one provenance fetch. Every other request shape takes the parent's SQL
arm untouched.

One-envelope rule (program amendment, Wave RA): the rows this arm
returns carry exactly the SQL arm's keys plus ``score`` — no new
envelope keys anywhere. ``vector_index_mode`` stays ``exact_scan``: the
BLAS read is an exact scan of the whole tenant matrix. A fresh derivation
inside a request logs one line and never surfaces a new reason string.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
from typing import Any

from corpus_kb.kernels.arena_catchup import (
    catch_up_delta,
    compact_arena,
    delta_matches,
)
from corpus_kb.kernels.arena_derive import (
    FRESHNESS_SQL,
    catch_up_status,
)
from corpus_kb.kernels.arena_files import arena_root, read_pointer
from corpus_kb.kernels.arena_search import arena_top_k, forget_arena
from corpus_kb.storage.duckdb_search import (
    DEDUP_PREDICATE,
    REASON_NO_EMBEDDER,
    REASON_ZERO_QUERY,
    SELECT_LIST,
    DuckDbSearchBackend,
    QueryEmbedder,
    _all_zero,
)

logger = logging.getLogger(__name__)

#: How long a fresh-probe verdict may stand in for a re-probe. Derived
#: indexes refresh on this lag; the probe itself is two columnar
#: aggregates over the tenant join.
FRESH_TTL_SECONDS = 15.0

#: The arena read over-fetches candidates so tombstones that landed
#: inside the freshness window still leave a full page after the
#: provenance filters.
OVERFETCH = 2

_fresh_since: dict[tuple[str, str, str], float] = {}


class ArenaDuckDbSearchBackend(DuckDbSearchBackend):
    """The DuckDB search arms, with the arena read on the dense arm."""

    def __init__(
        self,
        embedder: QueryEmbedder | None = None,
        config: dict[str, Any] | None = None,
        *,
        arena_dir: Path | None = None,
        run_sync: Any = None,
    ) -> None:
        super().__init__(embedder=embedder, config=config)
        self._arena_dir = arena_dir
        self._run_sync = run_sync

    async def _vector_rows(
        self, request: Any, gateway: Any, tenant_id: str, k: int
    ) -> tuple[list[Any], str | None]:
        """Arena read when it can serve; the parent SQL arm otherwise."""
        if (
            self._arena_dir is None
            or self._run_sync is None
            or request.dynamic_predicates
            or not self._exclude_degraded
        ):
            return await super()._vector_rows(request, gateway, tenant_id, k)
        if self._embedder is None:
            return [], REASON_NO_EMBEDDER
        embedded = self._embedder.embed(request.semantic_query)
        query_vector = await embedded if inspect.isawaitable(embedded) else embedded
        if _all_zero(query_vector):
            return [], REASON_ZERO_QUERY
        model = str(getattr(self._embedder, "model", "") or "")
        if not model:
            # An embedder that names no model cannot key a derivation
            # (the model is part of the arena's identity); the SQL arm
            # serves, exactly as it did before this plane existed.
            return await super()._vector_rows(request, gateway, tenant_id, k)
        limit = max(self._retrieval_settings.vector_candidates, k * 2)
        rows = await self._arena_rows(gateway, tenant_id, model, query_vector, limit)
        if rows is not None:
            return rows, None
        # Fall back through the parent arm (its embed call hits the
        # embedder's RAM cache, so no backend round trip repeats).
        return await super()._vector_rows(request, gateway, tenant_id, k)

    async def _arena_rows(
        self,
        gateway: Any,
        tenant_id: str,
        model: str,
        query_vector: list[float],
        limit: int,
    ) -> list[dict[str, Any]] | None:
        """Derive if behind, scan, fetch provenance; ``None`` falls back."""
        try:
            if not await self._ensure_fresh(gateway, tenant_id, model):
                return None
            hits = await asyncio.to_thread(
                arena_top_k,
                self._arena_dir,
                tenant_id,
                model,
                query_vector,
                limit * OVERFETCH,
            )
            if hits is None:
                return None
            if not hits:
                return []
            scores = dict(hits)
            placeholders = ", ".join(["?"] * len(hits))
            rows = await gateway.fetch(
                f"SELECT {SELECT_LIST} FROM chunks"
                f" JOIN documents ON chunks.doc_id = documents.doc_id"
                f" WHERE chunks.chunk_id IN ({placeholders}) {DEDUP_PREDICATE}",
                *[chunk_id for chunk_id, _ in hits],
            )
            shaped = [
                dict(row) | {"score": scores[str(row["chunk_id"])]}
                for row in rows
                if str(row["chunk_id"]) in scores
            ]
            shaped.sort(key=lambda row: (-float(row["score"]), str(row["chunk_id"])))
            return shaped[:limit]
        except Exception as exc:
            logger.warning("Arena arm skipped; the SQL arm serves: %s: %s", type(exc).__name__, exc)
            return None

    async def _ensure_fresh(self, gateway: Any, tenant_id: str, model: str) -> bool:
        """Probe the table against the pointer; derive on any drift.

        Returns False when the caller should use SQL (no arena possible).
        """
        assert self._arena_dir is not None
        root = self._arena_dir
        cache_key = (str(self._arena_dir), tenant_id, model)
        now = asyncio.get_running_loop().time()
        if now - _fresh_since.get(cache_key, 0.0) < FRESH_TTL_SECONDS:
            return True
        pointer = await asyncio.to_thread(read_pointer, self._arena_dir, tenant_id)
        probe = await gateway.fetchrow(FRESHNESS_SQL, tenant_id, model)
        total = int(probe["total"]) if probe is not None else 0
        watermark = probe["watermark"] if probe is not None else None
        watermark_iso = watermark.isoformat() if watermark is not None else None
        fresh_pointer = (
            pointer is not None and catch_up_status(pointer, model, total, watermark_iso) == "fresh"
        )
        if fresh_pointer and delta_matches(root, tenant_id, total, watermark_iso):
            _fresh_since[cache_key] = now
            return True
        # Wave 1c: the catch-up extends the delta first (append what the
        # table gained, tombstone what it lost); the full re-derive runs
        # only when the kernel says so (a model switch, no pointer,
        # tombstones past 10 percent, or a count that still drifts).
        outcome = await self._run_sync(
            lambda conn: catch_up_delta(conn, root, tenant_id, model, total, watermark_iso)
        )
        if outcome.needs_compact:
            report = await self._run_sync(lambda conn: compact_arena(conn, root, tenant_id, model))
            logger.info(
                "Arena compacted: epoch %d, %d rows, %d dims, %.0f ms (%s).",
                report.epoch,
                report.rows,
                report.dims,
                report.seconds * 1000.0,
                outcome.reason or "drift",
            )
            forget_arena(self._arena_dir, tenant_id)
        else:
            logger.info(
                "Arena caught up: %d appended, %d skipped, %d tombstoned, %.0f ms.",
                outcome.appended,
                outcome.skipped,
                outcome.tombstoned,
                outcome.seconds * 1000.0,
            )
        _fresh_since[cache_key] = asyncio.get_running_loop().time()
        return True


def maybe_arena_backend(
    pool: Any, embedder: QueryEmbedder | None, config: dict[str, Any] | None
) -> ArenaDuckDbSearchBackend | None:
    """Build the arena backend for a file-backed DuckDbGateway, else None.

    The composition seam: only this factory (in the handlers plane) may
    hand a kernel-plane-backed backend to the pipeline; storage keeps
    building the plain SQL backend everywhere else (tests, parity legs).
    """
    db_path = getattr(pool, "db_path", None)
    arena_dir = arena_root(db_path) if db_path else None
    run_sync = getattr(pool, "run_sync", None)
    model = getattr(embedder, "model", None)
    if arena_dir is None or run_sync is None or not model:
        # No arena is possible: a memory database, a direct-built
        # gateway, or an embedder that names no model (the model keys
        # the derivation). The plain SQL backend serves.
        return None
    return ArenaDuckDbSearchBackend(
        embedder=embedder, config=config, arena_dir=arena_dir, run_sync=run_sync
    )
