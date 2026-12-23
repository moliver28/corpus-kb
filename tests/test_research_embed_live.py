"""Live-Ollama proof of the research embed boundary (todo-11, requires_ollama).

Ground truth on this host: qwen3-embedding:8b-q8_0 emits 4096 dims; the
research boundary MRL-slice-normalizes to EXACTLY 1024 with unit norm and
round-trips through the write-once embedding_cache (second call is a cache
hit: zero embedder invocations, asserted via a call counter).
"""

from __future__ import annotations

import socket

import pytest
from research_db import TEST_TENANT

from corpus_kb.projections.research._embed import (
    RESEARCH_DIMENSIONS,
    RESEARCH_DIMENSIONS_2560,
    ResearchEmbedder,
)
from corpus_kb.rag.embedder import OllamaEmbedder

pytestmark = [pytest.mark.requires_postgres, pytest.mark.requires_ollama, pytest.mark.ollama]

OLLAMA_URL = "http://localhost:11434"


def _ollama_up() -> bool:
    try:
        with socket.create_connection(("localhost", 11434), timeout=2):
            return True
    except OSError:
        return False


def _model_pulled(model: str) -> bool:
    """True when Ollama lists ``model`` in /api/tags (localhost constant)."""
    import json
    from urllib.request import urlopen

    try:
        with urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as resp:
            tags = json.load(resp)
    except OSError:
        return False
    return any(str(m.get("name", "")).startswith(model) for m in tags.get("models", []))


async def test_qwen3_slice_is_exactly_1024_and_cached(research_pool):
    if not _ollama_up():
        pytest.skip("Ollama not reachable")
    if not _model_pulled("qwen3-embedding:8b-q8_0"):
        pytest.skip(
            "qwen3-embedding:8b-q8_0 is not pulled on this host (ollama pull to run this leg)"
        )

    calls = {"n": 0}

    class Counting(OllamaEmbedder):
        def embed_batch(self, texts):  # type: ignore[override]
            calls["n"] += 1
            return super().embed_batch(texts)

    raw = Counting(
        {
            "embedding": {
                "model": "qwen3-embedding:8b-q8_0",
                "base_url": OLLAMA_URL,
                "dimensions": 4096,
                "batch_size": 4,
            }
        }
    )
    embedder = ResearchEmbedder(
        research_pool,
        raw,
        model_revision="qwen3-8b-mrl1024",
        target_dimensions=RESEARCH_DIMENSIONS,
    )
    from uuid import UUID

    tenant = UUID(TEST_TENANT)
    text = "Support responded within the hour and built real trust."

    vector = await embedder.embed_cached(tenant, text)
    assert vector is not None, "qwen3 4096-dim must slice to 1024, not abstain"
    assert len(vector) == RESEARCH_DIMENSIONS
    norm = sum(x * x for x in vector) ** 0.5
    assert abs(norm - 1.0) < 0.02, "vector must be unit-normalized"

    calls_after_first = calls["n"]
    again = await embedder.embed_cached(tenant, text)
    assert again is not None
    assert again == pytest.approx(vector, abs=1e-6), "cache must return the same vector"
    assert calls["n"] == calls_after_first, "cache hit must make zero embedder calls"


async def test_qwen3_default_emits_2560_and_cached(research_pool):
    if not _ollama_up():
        pytest.skip("Ollama not reachable")
    if not _model_pulled("qwen3-embedding:4b"):
        pytest.skip("qwen3-embedding:4b is not pulled on this host (ollama pull to run this leg)")

    calls = {"n": 0}

    class Counting(OllamaEmbedder):
        def embed_batch(self, texts):  # type: ignore[override]
            calls["n"] += 1
            return super().embed_batch(texts)

    raw = Counting(
        {
            "embedding": {
                "model": "qwen3-embedding:4b",
                "base_url": OLLAMA_URL,
                "dimensions": 2560,
                "batch_size": 4,
            }
        }
    )
    embedder = ResearchEmbedder(research_pool, raw)
    from uuid import UUID

    tenant = UUID(TEST_TENANT)
    text = "The onboarding guide saved our team two hours."

    vector = await embedder.embed_cached(tenant, text)
    assert vector is not None, "qwen3 4b 2560-dim must emit 2560 at shipped default"
    assert len(vector) == RESEARCH_DIMENSIONS_2560
    norm = sum(x * x for x in vector) ** 0.5
    assert abs(norm - 1.0) < 0.02, "vector must be unit-normalized"

    calls_after_first = calls["n"]
    again = await embedder.embed_cached(tenant, text)
    assert again is not None
    assert again == pytest.approx(vector, abs=1e-2), "halfvec(2560) cache round-trip"
    assert calls["n"] == calls_after_first, "cache hit must make zero embedder calls"
