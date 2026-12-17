"""Cached 2560/1024-dim embedding boundary for the research read models.

Contract (todo-11 (c), D5 / SYNC-09):
  * default target width is 2560 (from ``research.embedder.dimensions``),
    stored in parallel ``embedding_2560`` columns while dual-writing the
    1024-dim MRL slice into ``embedding`` so the 1024 plane stays readable.
  * legacy 1024-emitting embedders (or ``research.embedder.dimensions: 1024``)
    emit 1024 dims on the 1024 plane and never pad to 2560.
  * below-1024 embedders (nomic 768) ABSTAIN: NULL vector + cache miss.
  * every embed goes through ``embedding_cache`` keyed
    ``(tenant_id, content_sha256, model, model_revision)``; cache hits make
    zero embedder calls. Zero/non-unit vectors are rejected.

The vector WRITE legs live in ``_embed_writes.py``.
"""

from __future__ import annotations

import hashlib
import logging
import math
from typing import Any

from corpus_kb.config import load_config
from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.projections.research._common_batch import cache_put_duck
from corpus_kb.rag.embedder import OllamaEmbedder, PgmlEmbedder, assert_unit_or_zero
from corpus_kb.rag.embedder_factory import aembed_batch
from corpus_kb.research.conn import Store, dialect_of, resolve_store, tenant_scope

logger = logging.getLogger(__name__)

# Schema-facing width aliases: 1024 legacy/MRL plane + 2560 parallel plane (D5).
RESEARCH_DIMENSIONS = RESEARCH_EMBEDDING_DIMENSIONS
RESEARCH_DIMENSIONS_2560 = EMBEDDING_DIMENSIONS
_SUPPORTED_WIDTHS = (RESEARCH_DIMENSIONS, RESEARCH_DIMENSIONS_2560)


def _configured_research_dimensions() -> int:
    """Read ``research.embedder.dimensions`` (2560 default, 1024 parallel)."""
    cfg = load_config()
    research_cfg = cfg.get("research")
    embedder_cfg = research_cfg.get("embedder") if isinstance(research_cfg, dict) else None
    raw = (
        embedder_cfg.get("dimensions", RESEARCH_DIMENSIONS_2560)
        if isinstance(embedder_cfg, dict)
        else RESEARCH_DIMENSIONS_2560
    )
    try:
        dims = int(raw)
    except (TypeError, ValueError):
        return RESEARCH_DIMENSIONS_2560
    return dims if dims in _SUPPORTED_WIDTHS else RESEARCH_DIMENSIONS_2560


class ResearchEmbedder:
    """embedding_cache-backed 2560/1024-dim embedder for the research projectors."""

    def __init__(
        self,
        pool: Store | None,
        embedder: OllamaEmbedder | PgmlEmbedder | Any,
        model_revision: str | None = None,
        gateway: Any = None,
        target_dimensions: int | None = None,
    ) -> None:
        self._store = resolve_store(pool, gateway)
        self._duck = dialect_of(self._store).is_duckdb
        self._embedder = embedder
        self.model = str(getattr(embedder, "model", "unknown"))
        requested = (
            int(target_dimensions)
            if target_dimensions is not None
            else _configured_research_dimensions()
        )
        self.target_dimensions = (
            requested if requested in _SUPPORTED_WIDTHS else RESEARCH_DIMENSIONS_2560
        )
        self.model_revision = (
            model_revision if model_revision is not None else str(self.target_dimensions)
        )

    def _embedder_supports_2560(self) -> bool:
        raw_dims = getattr(self._embedder, "dimensions", None)
        if isinstance(raw_dims, int) and raw_dims > 0:
            return raw_dims >= RESEARCH_DIMENSIONS_2560
        return True

    async def embed_cached(self, tenant_id: Any, text: str) -> list[float] | None:
        """Return a 2560-dim or 1024-dim unit vector for text, or None to abstain."""
        content_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        cached = await self._cache_get(tenant_id, content_sha)
        if cached is not None:
            return cached

        vector = await self._embed(text)
        if vector is None:
            return None
        await self._cache_put(tenant_id, content_sha, vector)
        return vector

    async def _cache_get(self, tenant_id: Any, content_sha: str) -> list[float] | None:
        async with tenant_scope(self._store, tenant_id) as conn:
            row = await conn.fetchrow(
                """
                SELECT embedding, embedding_2560 FROM embedding_cache
                WHERE tenant_id = $1 AND content_sha256 = $2
                  AND model = $3 AND model_revision = $4
                """,
                str(tenant_id),
                content_sha,
                self.model,
                self.model_revision,
            )
        if row is None:
            return None
        if self.target_dimensions == RESEARCH_DIMENSIONS_2560:
            if row["embedding_2560"] is not None:
                return _parse_pg_vector(row["embedding_2560"])
            if self._embedder_supports_2560():
                return None
        return _parse_pg_vector(row["embedding"])

    async def _cache_put(self, tenant_id: Any, content_sha: str, vector: list[float]) -> None:
        is_2560 = len(vector) == RESEARCH_DIMENSIONS_2560
        if self._duck:
            # Wave 2b: the row rides the Arrow lane (one-row fixed-size
            # float32 table instead of bound text literals).
            async with tenant_scope(self._store, tenant_id) as conn:
                await cache_put_duck(
                    conn,
                    tenant_id,
                    content_sha,
                    self.model,
                    self.model_revision,
                    _slice_normalize(vector, RESEARCH_DIMENSIONS) if is_2560 else vector,
                    vector if is_2560 else None,
                )
            return
        cast_1024 = "$6::vector"
        if is_2560:
            cast_2560 = f"$7::halfvec({RESEARCH_DIMENSIONS_2560})"
            vec_1024 = _slice_normalize(vector, RESEARCH_DIMENSIONS)
            async with tenant_scope(self._store, tenant_id) as conn:
                await conn.execute(
                    f"""
                    INSERT INTO embedding_cache
                    (tenant_id, content_sha256, model, model_revision, dim,
                     embedding, embedding_2560)
                    VALUES ($1, $2, $3, $4, $5, {cast_1024}, {cast_2560})
                    ON CONFLICT (tenant_id, content_sha256, model, model_revision) DO UPDATE
                    SET embedding_2560 = EXCLUDED.embedding_2560
                    WHERE embedding_cache.embedding_2560 IS NULL
                    """,
                    str(tenant_id),
                    content_sha,
                    self.model,
                    self.model_revision,
                    RESEARCH_DIMENSIONS,
                    _to_pg_vector(vec_1024),
                    _to_pg_vector(vector),
                )
            return

        async with tenant_scope(self._store, tenant_id) as conn:
            await conn.execute(
                f"""
                INSERT INTO embedding_cache
                (tenant_id, content_sha256, model, model_revision, dim, embedding)
                VALUES ($1, $2, $3, $4, $5, {cast_1024})
                ON CONFLICT (tenant_id, content_sha256, model, model_revision) DO NOTHING
                """,
                str(tenant_id),
                content_sha,
                self.model,
                self.model_revision,
                RESEARCH_DIMENSIONS,
                _to_pg_vector(vector),
            )

    async def _embed(self, text: str) -> list[float] | None:
        raw = (await aembed_batch(self._embedder, [text]))[0]
        if not raw or all(v == 0.0 for v in raw):
            logger.warning("research embed degraded (zero vector); abstaining, not caching")
            return None
        if len(raw) < RESEARCH_DIMENSIONS:
            logger.warning(
                "research embedder %s emits %d dims < %d; abstaining (never pad)",
                self.model,
                len(raw),
                RESEARCH_DIMENSIONS,
            )
            return None
        emit_dim = (
            RESEARCH_DIMENSIONS_2560
            if (
                self.target_dimensions == RESEARCH_DIMENSIONS_2560
                and len(raw) >= RESEARCH_DIMENSIONS_2560
            )
            else RESEARCH_DIMENSIONS
        )
        sliced = _slice_normalize(raw, emit_dim)
        try:
            assert_unit_or_zero(sliced)
        except ValueError:
            logger.warning("research embed non-unit output; abstaining")
            return None
        return sliced


def _parse_pg_vector(value: Any) -> list[float]:
    """asyncpg returns pgvector columns as their text form ('[a,b,...]')."""
    if isinstance(value, str):
        return [float(part) for part in value.strip("[]").split(",") if part]
    return [float(v) for v in value]


def _slice_normalize(vec: list[float], dim: int) -> list[float]:
    sliced = vec[:dim]
    norm = math.sqrt(sum(x * x for x in sliced))
    if norm == 0.0:
        return sliced
    return [x / norm for x in sliced]


def _to_pg_vector(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.9g}" for v in vec) + "]"
