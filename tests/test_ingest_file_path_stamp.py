"""Per-chunk ``file_path`` provenance on the plain file-ingest path (#638 F9).

The store side (``ingest_batch.insert_chunks``) has always read
``chunk.metadata["file_path"]`` into ``chunks.file_path``; no producer
stamped it on the plain file-ingest path, so DuckDB persisted NULL per
chunk. The pipeline now stamps it (``plan.py``, ``is_file`` arm) and
this test proves persistence through the real gateway: ingest one small
markdown file, read ``chunks.file_path`` back, and confirm the text
ingest stays unstamped. Hermetic: DuckDB file, stubbed embed and
extract, no Postgres, no Ollama.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"

DOC_TEXT = """# Alpha

First section body text with enough words to stand alone as a chunk.

# Beta

Second section body text, plain markdown, inside the same document.
"""


def _pipeline_config() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": 2560},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
    }


async def _stub_embed(chunks: list[Any], _config: dict[str, Any], **_kw: Any):
    for chunk in chunks:
        chunk.embedding = [0.001] * 2560
    return False, None


@pytest.fixture
async def duckdb_gateway(tmp_path: Path):
    """A migrated tmp .duckdb file behind one DuckDbGateway."""
    path = tmp_path / "file-path-stamp.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def test_file_ingest_stamps_chunk_file_path_and_persists(
    duckdb_gateway: DuckDbGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every stored chunk carries the source path in ``chunks.file_path``."""
    monkeypatch.setattr(ingest_common, "embed_chunks", _stub_embed)
    source = tmp_path / "notes.md"
    source.write_text(DOC_TEXT, encoding="utf-8")

    result = await ingest_common.run_pipeline(
        DOC_TEXT,
        "markdown",
        str(source),
        _pipeline_config(),
        duckdb_gateway,
        TENANT,
        is_file=True,
        strategy_name="markdown_sections",
    )
    assert result["status"] == "success", result
    assert result["chunk_count"] >= 1

    rows = await duckdb_gateway.fetch("SELECT file_path FROM chunks WHERE tenant_id = $1", TENANT)
    assert rows, "the ingest must store chunks"
    assert all(str(row["file_path"]) == str(source) for row in rows)


async def test_text_ingest_leaves_chunk_file_path_null(
    duckdb_gateway: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text ingest has no file: the stamp must not fire."""
    monkeypatch.setattr(ingest_common, "embed_chunks", _stub_embed)

    result = await ingest_common.run_pipeline(
        DOC_TEXT,
        "markdown",
        "adhoc-source-label",
        _pipeline_config(),
        duckdb_gateway,
        TENANT,
        is_file=False,
        strategy_name="markdown_sections",
    )
    assert result["status"] == "success", result

    rows = await duckdb_gateway.fetch("SELECT file_path FROM chunks WHERE tenant_id = $1", TENANT)
    assert rows, "the ingest must store chunks"
    assert all(row["file_path"] is None for row in rows)
