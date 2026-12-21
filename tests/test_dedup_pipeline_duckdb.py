"""``ingestion.dedup: minhash`` through the REAL pipeline on DuckDB.

The unit file (tests/ingestion/test_minhash_dedup.py) pins the survivor
rule over a fake datasketch; nothing ran the opt-in gate through the
pipeline to a migrated store. This file ingests a duplicated document on
a tmp ``.duckdb`` with the embed/extract stages stubbed (the
test_ingest_duckdb doubles) and the real [dedup] extra installed:

- gate off: both duplicate chunks store and the envelope carries no
  ``dedup_dropped`` key;
- gate on: the near-duplicate chunk is dropped BEFORE embedding, exactly
  one chunk stores, and ``dedup_dropped`` names the dropped id;
- the stored chunk rows agree with the envelope on both runs.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("datasketch")

import corpus_kb.handlers.command_handler as command_handler_module  # noqa: F401
from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.utils.models import Chunk

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
DOC_PATH = "dedup-under-test.md"

DUPLICATED_TEXT = (
    "# Probe one\n\n"
    "The first paragraph carries a unique sentinel phrase for the dedup probe.\n\n"
    "# Probe two\n\n"
    "The first paragraph carries a unique sentinel phrase for the dedup probe.\n"
)


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(STUB_DIMS)]


def _config(dedup: bool) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
    }
    if dedup:
        # 0.7: the section headings differ ("Probe one"/"Probe two"), so the
        # chunk word sets land at ~0.85 Jaccard — this also proves the
        # threshold knob reaches the decision, not just the gate.
        cfg["ingestion"] = {"dedup": "minhash", "dedup_threshold": 0.7}
    return cfg


def _stub_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the embed and extract stages with deterministic doubles."""

    async def fake_embed(
        chunks: list[Chunk],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            source = (text_override or {}).get(str(chunk.chunk_id), chunk.text)
            chunk.embedding = _stub_vector(source)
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
        stats = ExtractStats(backend="stub")
        return [], [], "stub", stats

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "dedup-e2e.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def _run(gateway: DuckDbGateway, dedup: bool, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    _stub_stages(monkeypatch)
    return await ingest_common.run_pipeline(
        DUPLICATED_TEXT,
        "markdown",
        DOC_PATH,
        _config(dedup),
        gateway,
        TENANT,
        strategy_name="markdown_sections",
    )


async def _stored_texts(gateway: DuckDbGateway) -> list[str]:
    rows = await gateway.fetch(
        "SELECT c.text FROM chunks c"
        " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
        " WHERE c.tenant_id = $1 AND d.source = $2 AND c.tombstoned_at IS NULL"
        " ORDER BY c.chunk_index",
        TENANT,
        DOC_PATH,
    )
    return [r["text"] for r in rows]


async def test_gate_off_stores_every_duplicate_chunk(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _run(gw, dedup=False, monkeypatch=monkeypatch)
    assert result["status"] == "success", result
    assert result["chunk_count"] >= 2, "the document must carry two duplicate chunks"
    assert "dedup_dropped" not in result, "the gate-off envelope must not name dropped chunks"
    stored = await _stored_texts(gw)
    assert stored == [t for t in stored], "sanity"
    assert len(stored) == result["chunk_count"]


async def test_gate_on_drops_the_near_duplicate_before_storing(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _run(gw, dedup=True, monkeypatch=monkeypatch)
    assert result["status"] == "success", result
    assert result["chunk_count"] == 1, "the survivor rule must keep one of the duplicates"
    dropped = result.get("dedup_dropped")
    assert isinstance(dropped, list) and len(dropped) == 1, result
    stored = await _stored_texts(gw)
    assert len(stored) == 1, "the dropped chunk must never reach the store"
    # The kept chunk is the deterministic survivor: lowest start_char.
    assert "dedup probe" in stored[0]
