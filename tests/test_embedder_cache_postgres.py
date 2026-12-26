"""Postgres roundtrip for the embedding cache composite key (issue #548).

Lives outside ``tests/test_embedder_cache.py`` because that module carries
the module-level ``ollama`` marker and is deselected whenever the CI path
gate is closed, while this test needs Postgres only.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from corpus_kb.rag.embedder import _sha256_key
from corpus_kb.rag.embedder_cache import SCHEMA_EMBEDDING_WIDTH, EmbeddingCache

pytestmark = [pytest.mark.requires_postgres]

_DIM = SCHEMA_EMBEDDING_WIDTH


@pytest.mark.asyncio
async def test_postgres_backend_roundtrip(pg_pool: Any) -> None:
    """The real halfvec literal and ANY(VARCHAR[]) path, on asyncpg (#548).

    FakePgGateway never parses the ::halfvec text literal or the array
    binding, so only a live server proves the wire format: store through
    executemany, read through the model-filtered lookup, compare floats.
    The second model proves the composite key: its row must coexist.
    """
    from corpus_kb.storage.gateway import PostgresGateway

    gateway = PostgresGateway(pg_pool)
    cache = EmbeddingCache(gateway, "qwen3-embedding:4b", _DIM)
    key = _sha256_key(f"pg roundtrip {uuid4()}")
    # Halves are exact in halfvec (float16), so approx() compares the wire
    # format, not a rounding error.
    vector = [(i % 8) / 8.0 for i in range(_DIM)]
    # Per-test reset, then cleanup in finally: this key starts with no rows
    # even if an earlier interrupted run left some behind.
    await pg_pool.execute("DELETE FROM embedding_cache_2560 WHERE sha256 = $1", key)
    try:
        await cache.store([key], [vector])
        assert (await cache.lookup([key]))[key] == pytest.approx(vector)

        other = EmbeddingCache(gateway, "another-model", _DIM)
        await other.store([key], [[0.25] * _DIM])
        assert (await other.lookup([key]))[key] == pytest.approx([0.25] * _DIM)
        assert (await cache.lookup([key]))[key] == pytest.approx(vector)
        assert (
            await pg_pool.fetchval(
                "SELECT count(*) FROM embedding_cache_2560 WHERE sha256 = $1", key
            )
            == 2
        )
    finally:
        await pg_pool.execute("DELETE FROM embedding_cache_2560 WHERE sha256 = $1", key)
