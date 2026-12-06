"""PostgresML in-database embedder (split out of ``embedder.py``).

:class:`PgmlEmbedder` calls ``pgml.embed`` inside Postgres over the
caller's asyncpg pool: one SQL round-trip per sub-batch, zero vectors on
any failure. The class moved here verbatim so the Ollama embedder file
stays under its size ceiling; ``embedder.py`` re-exports it, so every
``from corpus_kb.rag.embedder import PgmlEmbedder`` keeps working.

The config helper readers (``_str_or_default``/``_int_or_default``) moved
with it; ``embedder.py`` imports them back for :class:`FakeEmbedder`.
The shipped embedding defaults stay defined in ``embedder.py`` (the
three-way sync with the config files) and are read lazily here — one
function-level import, no module-level cycle.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.config import load_config

logger = logging.getLogger(__name__)


def _str_or_default(config: dict[str, Any], key: str, default: str) -> str:
    value = config.get(key, default)
    return str(value) if value is not None else default


def _int_or_default(config: dict[str, Any], key: str, default: int) -> int:
    value = config.get(key, default)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    return default


class PgmlEmbedder:
    """Embedder that calls PostgresML for in-database embeddings.

    Sends each sub-batch of at most ``batch_size`` texts in a single
    ``SELECT * FROM pgml.embed($1, $2::text[])`` call via asyncpg.
    On connection failure logs a warning and returns zero-vectors.
    """

    DEFAULT_BATCH_SIZE = 100
    MAX_BATCH_SIZE = 100

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        pool: asyncpg.Pool | None = None,
    ) -> None:
        # The defaults live in embedder.py (three-way sync with the config
        # files); a function-level import keeps the module graph acyclic.
        from corpus_kb.rag.embedder import DEFAULT_EMBEDDING_DIMENSIONS, DEFAULT_EMBEDDING_MODEL

        self._config = config or load_config()
        embedding = cast(dict[str, Any], self._config.get("embedding", {}))
        self.model = _str_or_default(embedding, "model", DEFAULT_EMBEDDING_MODEL)
        self.dimensions = _int_or_default(embedding, "dimensions", DEFAULT_EMBEDDING_DIMENSIONS)
        raw_batch_size = _int_or_default(embedding, "batch_size", self.DEFAULT_BATCH_SIZE)
        self.batch_size = max(1, min(self.MAX_BATCH_SIZE, raw_batch_size))
        self._pool = pool

    async def embed(self, text: str) -> list[float]:
        """Return a single embedding vector for ``text``."""
        result = await self.embed_batch([text])
        return result[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Return embedding vectors for ``texts`` via PostgresML.

        One SQL round-trip per sub-batch of at most ``batch_size`` texts;
        the whole sub-batch is sent as a single TEXT[] array parameter.
        Falls back to zero-vectors on connection failure.
        """
        if not texts:
            return []
        if self._pool is None:
            logger.warning("PgmlEmbedder has no pool; returning zero vectors.")
            return [[0.0] * self.dimensions for _ in texts]

        results: list[list[float]] = []
        try:
            async with self._pool.acquire() as conn:
                for start in range(0, len(texts), self.batch_size):
                    batch = texts[start : start + self.batch_size]
                    rows = await conn.fetch(
                        "SELECT * FROM pgml.embed($1, $2::text[])",
                        self.model,
                        batch,
                    )
                    if len(rows) != len(batch):
                        logger.warning(
                            "pgml.embed returned %d rows for %d texts; "
                            "returning zero vectors for this sub-batch.",
                            len(rows),
                            len(batch),
                        )
                        results.extend([[0.0] * self.dimensions for _ in batch])
                        continue
                    results.extend(list(row["embed"]) for row in rows)
        except Exception as exc:
            logger.warning("PostgresML embed failed: %s; returning zero vectors.", exc)
            return [[0.0] * self.dimensions for _ in texts]
        return results
