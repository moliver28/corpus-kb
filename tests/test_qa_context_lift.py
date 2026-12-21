"""The transcript ``qa_context`` lift: chunk metadata -> the chunks column.

Migration 023 added ``chunks.qa_context`` as the retrieval read model and
``retrieval.qa_context_in_fts`` reads ``chunks.qa_context->>'question'``;
the transcript strategy carries the object on chunk metadata — but the
store paths never lifted it into the column, so the opt-in FTS arm read
an always-NULL column and could never match question-only wording through
real data. These tests pin the lift on both engines through the REAL
pipeline (embed/extract stubbed):

- a real transcript ingest fills the column on every qa chunk;
- the column matches the metadata object exactly;
- a re-ingest (the update path) keeps the column in lockstep.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.utils.models import Chunk

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560

TRANSCRIPT_TEXT = (
    "Q1\n0:01\nWhat is the quiet zebra protocol?\n"
    "P2\n0:09\nThe zebra protocol involves slow migration.\n"
)


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(STUB_DIMS)]


def _config() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
        "statements": {"enabled": False},
    }


def _stub_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_embed(
        chunks: list[Chunk],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = _stub_vector(chunk.text)
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    async def fake_extract(
        chunks: list[Chunk],
        ontology: Any,
        source_document_id: str,
        config: dict[str, Any],
        pool: Any = None,
    ) -> tuple[list[Any], list[Any], str, ExtractStats]:
        return [], [], "stub", ExtractStats(backend="stub")

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


async def _qa_column_rows(gateway: DuckDbGateway, source: str) -> list[tuple[int, Any, Any]]:
    rows = await gateway.fetch(
        "SELECT c.chunk_index, c.metadata->'qa_context' AS meta_qa, c.qa_context"
        " FROM chunks c"
        " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
        " WHERE c.tenant_id = $1 AND d.source = $2 ORDER BY c.chunk_index",
        TENANT,
        source,
    )
    return [(int(r["chunk_index"]), r["meta_qa"], r["qa_context"]) for r in rows]


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "qa-context.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def test_transcript_ingest_fills_the_qa_context_column_duckdb(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_stages(monkeypatch)
    source = f"qa-lift-{uuid.uuid4().hex[:8]}"
    result = await ingest_common.run_pipeline(
        TRANSCRIPT_TEXT,
        "transcript",
        source,
        _config(),
        gw,
        TENANT,
    )
    assert result["status"] == "success", result
    rows = await _qa_column_rows(gw, source)
    assert rows, "the transcript must land chunk rows"
    qa_rows = [r for r in rows if r[1] is not None]
    assert qa_rows, "the transcript strategy must stamp qa_context metadata"
    for _index, meta_qa, column in qa_rows:
        assert column is not None, "the store must lift metadata qa_context into the column"
        # DuckDB JSON columns fetch as strings; Postgres returns the object.
        stored = json.loads(column) if isinstance(column, str) else column
        meta_obj = json.loads(meta_qa) if isinstance(meta_qa, str) else meta_qa
        assert stored["question"] == meta_obj["question"]
        assert stored["exchange_id"] == meta_obj["exchange_id"]
        assert json.loads(json.dumps(stored)) == json.loads(json.dumps(meta_obj))


async def test_reingest_update_path_keeps_the_column_in_lockstep(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_stages(monkeypatch)
    source = f"qa-lift-{uuid.uuid4().hex[:8]}"
    first = await ingest_common.run_pipeline(
        TRANSCRIPT_TEXT, "transcript", source, _config(), gw, TENANT
    )
    assert first["status"] == "success", first
    changed = TRANSCRIPT_TEXT.replace("slow migration", "fast migration")
    second = await ingest_common.run_pipeline(changed, "transcript", source, _config(), gw, TENANT)
    assert second["status"] == "success", second
    rows = await _qa_column_rows(gw, source)
    qa_rows = [r for r in rows if r[1] is not None]
    assert qa_rows, "the rewritten transcript must still stamp qa_context metadata"
    for _index, meta_qa, column in qa_rows:
        assert column is not None
        stored = json.loads(column) if isinstance(column, str) else column
        meta_obj = json.loads(meta_qa) if isinstance(meta_qa, str) else meta_qa
        assert stored["question"] == meta_obj["question"]


@pytest.mark.requires_postgres
async def test_transcript_ingest_fills_the_qa_context_column_postgres(
    pg_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PG twin of the duckdb leg: the lift runs on the batch insert path.

    The shared test database keeps rows from other tests, so this leg
    keys on a unique source and deletes its document rows at the end
    (the documents FKs cascade to chunks and vectors).
    """
    _stub_stages(monkeypatch)
    source = f"qa-lift-pg-{uuid.uuid4().hex[:8]}"
    config = dict(_config())
    config["database"] = {"backend": "postgres"}
    try:
        result = await ingest_common.run_pipeline(
            TRANSCRIPT_TEXT, "transcript", source, config, pg_pool, TENANT
        )
        assert result["status"] == "success", result
        rows = await pg_pool.fetch(
            "SELECT c.chunk_index, c.metadata->'qa_context' AS meta_qa, c.qa_context"
            " FROM chunks c"
            " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
            " WHERE c.tenant_id = $1 AND d.source = $2 ORDER BY c.chunk_index",
            TENANT,
            source,
        )
        assert rows, "the transcript must land chunk rows on Postgres"
        qa_rows = [r for r in rows if r["meta_qa"] is not None]
        assert qa_rows, "the transcript strategy must stamp qa_context metadata"
        for row in qa_rows:
            assert row["qa_context"] is not None, "the store must lift metadata into the column"
            raw_stored, raw_meta = row["qa_context"], row["meta_qa"]
            stored = json.loads(raw_stored) if isinstance(raw_stored, str) else raw_stored
            meta = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
            assert stored["question"] == meta["question"]
            assert stored["exchange_id"] == meta["exchange_id"]
    finally:
        async with pg_pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM documents WHERE tenant_id = $1 AND source = $2", TENANT, source
            )
