"""DuckDB lexical search sees an in-place chunk rewrite (RB-04).

Re-ingesting an edited document with the same chunk count used to leave
the static FTS index stale: the COUNT watermark matched and
``ensure_fts_index`` skipped the rebuild. The content signature now
detects the rewrite, and the write path marks the index dirty.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from corpus_kb.extraction import ExtractStats
from corpus_kb.storage.duckdb_fts import ensure_fts_index
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.tools import ingest_common

TENANT = "00000000-0000-0000-0000-000000000001"
DIMS = 2560


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(DIMS)]


async def _fake_embed(chunks, config, pool=None, text_override=None, document_text=None, meta=None):
    for chunk in chunks:
        chunk.embedding = _stub_vector(chunk.text)
    if meta is not None:
        meta["embedding_mode"] = "pooled"
    return False, None


async def _fake_extract(chunks, ontology, source_document_id, config, pool=None):
    return [], [], "stub", ExtractStats(backend="stub")


async def _lexical(gateway: DuckDbGateway, term: str) -> list[str]:
    rows = await gateway.fetch(
        "SELECT chunks.text FROM ("
        " SELECT chunks.chunk_id, fts_main_chunks.match_bm25(chunks.chunk_id, $1) AS score"
        " FROM chunks"
        ") AS scored JOIN chunks ON scored.chunk_id = chunks.chunk_id "
        "WHERE scored.score IS NOT NULL ORDER BY scored.score DESC, chunks.chunk_id ASC LIMIT 10",
        term,
    )
    return [str(row["text"]) for row in rows]


async def test_reingest_rewrite_updates_fts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

    db = tmp_path / "fts-stale.duckdb"
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    monkeypatch.setattr(ingest_common, "embed_chunks", _fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", _fake_extract)
    config = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
        "statements": {"enabled": False},
    }
    try:
        first = await ingest_common.run_pipeline(
            "alpha alpha alpha first version",
            "text",
            "doc.txt",
            config,
            gateway,
            TENANT,
            strategy_name="default",
        )
        assert first["status"] == "success"
        assert await ensure_fts_index(gateway) is True
        assert await _lexical(gateway, "alpha") == ["alpha alpha alpha first version"]

        second = await ingest_common.run_pipeline(
            "omega omega omega second version",
            "text",
            "doc.txt",
            config,
            gateway,
            TENANT,
            strategy_name="default",
        )
        assert second["status"] == "success"
        assert await gateway.fetchval("SELECT count(*) FROM chunks") == 1
        # The index still exists; the stale signature, not a missing index,
        # is what trips the rebuild.
        assert await gateway.fetchval("SELECT count(*) FROM fts_main_chunks.docs") == 1
        assert await ensure_fts_index(gateway) is True
        assert await _lexical(gateway, "omega") == ["omega omega omega second version"]
        assert await _lexical(gateway, "alpha") == []
    finally:
        await gateway.close()
