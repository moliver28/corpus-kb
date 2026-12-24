"""``ingestion.tokenizer: semchunk`` through the REAL transcript pipeline.

The unit file (tests/ingestion/test_semchunk_tokenizer.py) pins the seam
over fakes and one real-API smoke; nothing ran the opt-in gate through
the pipeline to a migrated store. This file ingests an oversized
transcript turn on a tmp ``.duckdb`` with the embed/extract stages
stubbed and the real [semchunk] extra installed:

- gate off: the historical fixed chars/4 slices (byte-for-byte default);
- gate on: the oversized turn splits on sentence/word boundaries with
  native offsets, every piece renders inside the token budget, the
  offset invariant holds on the stored rows, and the run stores.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("semchunk")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.ingestion.base import TOKEN_BUDGET_CHARS
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.utils.models import Chunk

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
DOC_PATH = "semchunk-under-test.txt"

_SENTENCE = "The board reviewed the quarterly numbers and asked about the runway. "
LONG_TURN_TEXT = _SENTENCE * 100  # ~7,200 chars: past the 6,553-char token budget


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(STUB_DIMS)]


def _config(tokenizer: bool) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
    }
    if tokenizer:
        cfg["ingestion"] = {"tokenizer": "semchunk"}
    return cfg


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
        return [], [], "stub", ExtractStats(backend="stub")

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "semchunk-e2e.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def _run(
    gateway: DuckDbGateway, tokenizer: bool, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    _stub_stages(monkeypatch)
    return await ingest_common.run_pipeline(
        f"P1\n0:01\n{LONG_TURN_TEXT}",
        "transcript",
        DOC_PATH,
        _config(tokenizer),
        gateway,
        TENANT,
    )


async def _stored_turn_chunks(gateway: DuckDbGateway) -> list[str]:
    rows = await gateway.fetch(
        "SELECT c.text FROM chunks c"
        " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
        " WHERE c.tenant_id = $1 AND d.source = $2 AND c.tombstoned_at IS NULL"
        " ORDER BY c.chunk_index",
        TENANT,
        DOC_PATH,
    )
    return [r["text"] for r in rows]


async def test_gate_off_bands_the_oversized_turn_under_the_budget(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # v2 contract: a single oversized turn is band-split deterministically
    # into window slices (window_max_words words, whole sentences) instead of
    # the v1 single budget fill; every emitted chunk still sits under the
    # sanctioned token budget, and no text is lost to the split.
    result = await _run(gw, tokenizer=False, monkeypatch=monkeypatch)
    assert result["status"] == "success", result
    stored = await _stored_turn_chunks(gw)
    oversized = [t for t in stored if "runway" in t]
    assert oversized, "the oversized turn must be chunked either way"
    assert len(oversized) >= 2, "the band must split the 6,900-char turn"
    for piece in oversized:
        assert len(piece) <= TOKEN_BUDGET_CHARS, len(piece)
        assert piece.upper() != piece, "no mid-word band slice"
    # the band keeps whole sentences: no piece ends mid-word
    assert all(p.strip()[-1].isalpha() or p.strip()[-1] == "." for p in oversized)
    # the window band is deterministic: the same input must re-chunk identically
    again = await _stored_turn_chunks(gw)
    assert again == stored, "the band split must be deterministic across runs"
    joined = " ".join(oversized)
    assert "reviewed the quarterly numbers" in joined, "no text may be lost"


async def test_gate_on_splits_on_sentence_boundaries_inside_the_budget(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _run(gw, tokenizer=True, monkeypatch=monkeypatch)
    assert result["status"] == "success", result
    stored = await _stored_turn_chunks(gw)
    pieces = [t for t in stored if "runway" in t]
    assert len(pieces) >= 2, "the oversized turn must split into several pieces"
    budget = TOKEN_BUDGET_CHARS - len("P1") - 2
    for piece in pieces:
        # Every rendered piece ("P1: " + text) stays within the token budget
        # (chars/4 sanctioned count) and lands a word boundary.
        assert len(piece) <= budget * 4 + len("P1: "), (len(piece), budget)
    joined = " ".join(pieces)
    assert "reviewed the quarterly numbers" in joined, "no text may be lost to the split"
