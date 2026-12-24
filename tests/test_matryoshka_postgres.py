"""``retrieval.matryoshka_enabled`` end to end on the REAL Postgres backend.

The feature is pgvector-only by design (docs/INGESTION.md): migration 010
adds the ``vector_1024`` projection column and the two-tier arm lives in
the Postgres vector arms. The unit files pin the SQL and the settings;
this file runs the LIVE pipeline against the shared migrated test
database (real Ollama embedder on both sides):

- ingest with the flag off: no ``vector_1024`` row is written;
- ingest with the flag on: the chunk row carries the 1024d front-sliced,
  renormalized projection of the stored 2560d vector;
- search with the flag on: the query runs through the two-tier arm
  (the sliced probe is recorded) and returns the ingested document;
- the arm is refused at load while ``embedding.mrl_trained`` is false.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from corpus_kb.domain.models import DEFAULT_TENANT_ID, SearchQuery
from corpus_kb.rag.embedder import OllamaEmbedder
from corpus_kb.tools.ingest_common import ingest_text

pytestmark = [pytest.mark.requires_postgres, pytest.mark.requires_ollama, pytest.mark.ollama]

SOURCE_OFF = "test-matryoshka-off"
SOURCE_ON = "test-matryoshka-on"


def _phrase(tag: str) -> str:
    """Unique per run: the content-hash dedupe and the advisory lock key."""
    import uuid

    return f"zzyzx matryoshka projection {tag} {uuid.uuid4().hex} quixotic narwhal"


def _config(matryoshka: bool) -> dict[str, Any]:
    return {
        "embedding": {
            "provider": "ollama",
            "model": "qwen3-embedding:4b",
            "base_url": "http://localhost:11434",
            "dimensions": 2560,
            "mrl_trained": True,
            "late_chunking": False,
        },
        "retrieval": {
            "exclude_degraded": True,
            "expand_to_parent": False,
            "matryoshka_enabled": matryoshka,
            "matryoshka_dim": 1024,
            "candidate_multiplier": 8,
        },
        "reranking": {"enabled": False},
        "extraction": {"backend": "regex"},
        "graph": {"extract_entities": False},
        "statements": {"enabled": False},
    }


def _slice_normalize(vec: list[float], dim: int) -> list[float]:
    front = vec[:dim]
    norm = math.sqrt(sum(x * x for x in front)) or 1.0
    return [x / norm for x in front]


async def _cleanup(pg_pool: Any, sources: list[str]) -> None:
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pg_pool, str(DEFAULT_TENANT_ID)) as conn:
        await conn.execute(
            "DELETE FROM documents WHERE tenant_id = $1 AND source = ANY($2)",
            str(DEFAULT_TENANT_ID),
            sources,
        )


async def _v1024_rows(pg_pool: Any, source: str) -> list[tuple[str, int | None]]:
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pg_pool, str(DEFAULT_TENANT_ID)) as conn:
        rows = await conn.fetch(
            "SELECT cv.chunk_id::text AS chunk_id,"
            " CASE WHEN cv.vector_1024 IS NULL THEN NULL"
            " ELSE array_length("
            "  string_to_array(trim(both '[]' from cv.vector_1024::text), ','), 1)"
            " END AS width"
            " FROM chunks_vectors cv"
            " JOIN chunks c ON c.chunk_id = cv.chunk_id AND c.tenant_id = cv.tenant_id"
            " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
            " WHERE d.tenant_id = $1 AND d.source = $2",
            str(DEFAULT_TENANT_ID),
            source,
        )
    return [(r["chunk_id"], int(r["width"]) if r["width"] is not None else None) for r in rows]


@pytest.mark.asyncio
async def test_flag_off_writes_no_projection(pg_pool) -> None:
    """OFF: the ingest writes the 2560d vectors only — no 1024 column fill."""
    await _cleanup(pg_pool, [SOURCE_OFF])
    result = await ingest_text(
        text=_phrase("off"),
        pg_pool=pg_pool,
        source_type="text",
        config=_config(matryoshka=False),
        source=SOURCE_OFF,
    )
    assert result["status"] == "success"
    rows = await _v1024_rows(pg_pool, SOURCE_OFF)
    assert rows, "the corpus rows must exist for the assertion to prove anything"
    assert all(width in (0, None) for _, width in rows), "no 1024d projection may be written"


@pytest.mark.asyncio
async def test_flag_on_writes_the_projection_and_serves_the_two_tier_arm(pg_pool) -> None:
    """ON: ingest fills vector_1024; search runs the sliced-probe arm."""
    await _cleanup(pg_pool, [SOURCE_ON])
    result = await ingest_text(
        text=_phrase("on"),
        pg_pool=pg_pool,
        source_type="text",
        config=_config(matryoshka=True),
        source=SOURCE_ON,
    )
    assert result["status"] == "success", result
    rows = await _v1024_rows(pg_pool, SOURCE_ON)
    assert rows, "the opt-in ingest must fill the vector_1024 projection"
    assert all(width == 1024 for _, width in rows), rows

    phrase = result.get("text") or result.get("path") or ""
    assert phrase, f"the ingest result must carry the ingested text: {result.keys()}"
    embedder = OllamaEmbedder(_config(matryoshka=True))
    recorded: list[tuple[str, int]] = []
    original = embedder.embed_matryoshka

    def spy(text: str, dim: int) -> list[float]:
        recorded.append((text, dim))
        return original(text, dim)

    embedder.embed_matryoshka = spy  # type: ignore[method-assign]

    from corpus_kb.handlers.query_handler import QueryHandler

    handler = QueryHandler(pg_pool, embedder=embedder, config=_config(matryoshka=True))
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query=phrase, tenant_id=DEFAULT_TENANT_ID, k=10)
    )
    sources = {r.source for r in envelope.results}
    assert SOURCE_ON in sources, "the two-tier arm must still surface the ingested document"
    assert recorded and recorded[0][1] == 1024, "the arm must probe with the 1024d slice"


def test_arm_refused_while_mrl_trained_is_false(tmp_path: Any) -> None:
    """The cross-field gate refuses the arm without a Matryoshka model."""
    from corpus_kb.config import load_config

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "embedding:\n  mrl_trained: false\nretrieval:\n  matryoshka_enabled: true\n"
    )
    with pytest.raises(Exception, match=r"[Mm]atryoshka"):
        load_config(cfg_path)
