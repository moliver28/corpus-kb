"""Degraded-mode pipeline test (Ollama unavailable)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from corpus_kb.config import load_config
from corpus_kb.domain.models import DEFAULT_TENANT_ID
from corpus_kb.storage.tenant_conn import tenant_connection
from corpus_kb.tools.ingest_tools import ingest_file

pytestmark = [pytest.mark.ollama]

_FIXTURE_DIR = Path(__file__).with_name("fixtures") / "langextract_recorded"
_SAMPLE_MD = Path(__file__).with_name("fixtures") / "ontology_sample.md"


def _build_degraded_config() -> dict[str, object]:
    """Build a config that points Ollama at a dead port."""
    config = load_config()
    graph = cast(dict[str, object], config.setdefault("graph", {}))
    graph["extractor"] = "langextract"
    graph["fixture_dir"] = str(_FIXTURE_DIR.resolve())
    graph["live_fallback"] = False
    embedding = cast(dict[str, object], config.setdefault("embedding", {}))
    embedding["model"] = "qwen3-embedding:4b"
    embedding["dimensions"] = 2560
    embedding["base_url"] = "http://localhost:99999"
    embedding["batch_size"] = 32
    return config


async def _delete_document(pg_pool, source: str) -> None:
    """See identical helper + rationale in tests/test_ingest_e2e.py: this
    test's fixed file-path source must start clean on every run since
    corpus_kb_test persists across test sessions. W4 hash-first dedup
    widened the probe to CONTENT: every row carrying the sample's hash
    goes too, or a row stored under another source answers the skip."""
    async with tenant_connection(pg_pool, DEFAULT_TENANT_ID) as conn:
        await conn.execute(
            "DELETE FROM documents WHERE tenant_id = $1 AND (source = $2 OR source LIKE $3)",
            str(DEFAULT_TENANT_ID),
            source,
            "%ontology_sample.md",
        )


@pytest.mark.asyncio
async def test_degraded_mode_ollama_unavailable(pg_pool) -> None:
    """Ingest with a dead Ollama port — degraded flags stay honest, but the
    zero-vector ingest is a PARTIAL ingest, never reported as success
    (ingest integrity: nothing reports success on a partial ingest; the
    ingest_runs ledger row closes as 'failed' and later re-ingests heal it
    instead of dedupe-skipping)."""
    await _delete_document(pg_pool, str(_SAMPLE_MD))
    config = _build_degraded_config()
    result = await ingest_file(str(_SAMPLE_MD), pg_pool, config=config)

    if result.get("embedding_mode") == "late-chunking":
        # W2-c: when the document path actually runs on the local HF stack,
        # a dead Ollama port no longer degrades it - the ingest genuinely
        # succeeds (the shipped default qwen3 tag is late-chunk-capable and
        # the dimension gate passes at 2560). The run's own mode is the
        # honest capability check: the extra's packages can import while its
        # model weights are still absent, and that run pools instead.
        assert result["status"] == "success"
        return
    assert result["status"] == "partial"
    assert result["degraded"] is True
    assert isinstance(result["errors"], list)
    assert len(result["errors"]) >= 1
    assert any("EmbeddingError" in error for error in result["errors"])
    entity_count = result["entity_count"]
    assert isinstance(entity_count, int)
    pg_chunk_count = result.get("pg_chunk_count", 0)
    assert isinstance(pg_chunk_count, int)
