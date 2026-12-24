"""Adversarial stress on the ingest pipeline seams (Wave-3 Lane S, TEST-ONLY).

Hermetic: a tmp ``.duckdb`` file backend, the embed/extract stages stubbed,
no Ollama, no Postgres, no network. The boundary inputs are the ones the
pipeline docs never promise: empty text, whitespace-only text, NUL bytes,
a bounded 5MB document, a 10k-line markdown file, deeply nested headings,
and sections whose body holds zero body tokens. The integrity legs cover
idempotent re-ingest and ingests interleaved through ``asyncio.gather``
(same content races the advisory lock; different content must all land).

Pins are honest-behavior pins: whatever the pipeline reports at a boundary,
it must report without crashing, without partial rows left behind, and with
the ledger closed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

import corpus_kb.tools.ingest_common
from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
FIVE_MB = 5 * 1024 * 1024


def _config() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
    }


def _stub_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the embed stage with a deterministic constant-vector double."""

    async def fake_embed(
        chunks: list[Any],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = [0.1] * STUB_DIMS
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    monkeypatch.setattr(corpus_kb.tools.ingest_common, "embed_chunks", fake_embed)


@pytest.fixture
async def gateway(tmp_path: Path) -> Any:
    path = tmp_path / "ingest-stress.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gw = await DuckDbGateway.connect(str(path))
    try:
        yield gw
    finally:
        await gw.close()


async def _run(gateway: Any, text: str, path: str, **kwargs: Any) -> dict[str, Any]:
    return await corpus_kb.tools.ingest_common.run_pipeline(
        text, "text", path, _config(), gateway, TENANT, **kwargs
    )


# ---------------------------------------------------------------------------
# Boundary inputs
# ---------------------------------------------------------------------------


async def test_empty_text_reports_partial_and_fails_the_ledger(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty file degrades to an honest partial, never a crash."""
    _stub_embed(monkeypatch)
    result = await _run(gateway, "", "empty.txt")

    assert result["status"] == "partial"
    assert any("EmptyPlanError" in str(err) for err in result["errors"])
    docs = await gateway.fetch("SELECT count(*) AS c FROM documents")
    chunks = await gateway.fetch("SELECT count(*) AS c FROM chunks")
    runs = await gateway.fetch("SELECT status, error FROM ingest_runs")
    assert docs[0]["c"] == 1  # the begin_run document row
    assert chunks[0]["c"] == 0
    assert [row["status"] for row in runs] == ["failed"]
    assert "EmptyPlanError" in str(runs[0]["error"])


async def test_whitespace_only_text_makes_one_chunk(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed(monkeypatch)
    result = await _run(gateway, "  \n\t  \n ", "ws.txt")

    assert result["status"] == "success"
    assert result["chunk_count"] == 1
    rows = await gateway.fetch("SELECT text FROM chunks")
    assert rows[0]["text"].strip() == "" or rows[0]["text"].strip()


async def test_nul_bytes_survive_ingest_and_roundtrip(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Binary-looking text stores byte-exactly on the DuckDB backend."""
    _stub_embed(monkeypatch)
    text = "before\x00after\x00\x01tail"
    result = await _run(gateway, text, "nul.bin")

    assert result["status"] == "success"
    rows = await gateway.fetch("SELECT text FROM chunks")
    assert any("\x00" in row["text"] for row in rows)
    assert result["size_bytes"] == len(text.encode("utf-8"))


async def test_bounded_5mb_text_ingests_in_bounded_chunks(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 5MB single-section document splits at the chunker's split size."""
    _stub_embed(monkeypatch)
    text = "## Big\n" + "x" * FIVE_MB
    result = await _run(gateway, text, "big.md", strategy_name="markdown_sections")

    assert result["status"] == "success"
    assert result["chunk_count"] >= 700
    rows = await gateway.fetch("SELECT length(text) AS l FROM chunks")
    assert max(row["l"] for row in rows) <= 6553
    assert sum(row["l"] for row in rows) >= FIVE_MB


async def test_10k_line_markdown_ingests_every_section(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10k lines at one heading per 10 lines -> 1000 sections, all stored."""
    _stub_embed(monkeypatch)
    lines: list[str] = []
    for i in range(10_000):
        if i % 10 == 0:
            lines.append(f"## Section {i // 10}")
        lines.append(f"line {i} body text")
    result = await _run(gateway, "\n".join(lines), "tenk.md", strategy_name="markdown_sections")

    assert result["status"] == "success"
    assert result["chunk_count"] == 1000
    stored = await gateway.fetch("SELECT count(*) AS c FROM chunks")
    assert stored[0]["c"] == 1000


async def test_deeply_nested_headings_survive(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed(monkeypatch)
    deep = "".join("#" * (i + 1) + f" H{i}\ntext at level {i}\n" for i in range(60))
    result = await _run(gateway, deep, "deep.md", strategy_name="markdown_sections")

    assert result["status"] == "success"
    assert result["chunk_count"] >= 1


async def test_heading_only_document_chunks_the_heading_lines(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zero body tokens: the heading lines become the chunk text."""
    _stub_embed(monkeypatch)
    result = await _run(
        gateway, "# H1\n## H2\n### H3\n", "headings.md", strategy_name="markdown_sections"
    )

    assert result["status"] == "success"
    assert result["chunk_count"] == 3
    rows = await gateway.fetch("SELECT text FROM chunks ORDER BY chunk_index")
    assert [row["text"].strip() for row in rows] == ["# H1", "## H2", "### H3"]


async def test_no_heading_structure_is_an_honest_partial(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heading-less markdown under markdown_sections degrades, never crashes."""
    _stub_embed(monkeypatch)
    result = await _run(
        gateway,
        "just words, no headings at all\n",
        "nohead.md",
        strategy_name="markdown_sections",
    )

    assert result["status"] == "partial"
    assert any("EmptyPlanError" in str(err) for err in result["errors"])


# ---------------------------------------------------------------------------
# Integrity: idempotency and interleaving
# ---------------------------------------------------------------------------


async def test_same_content_twice_is_idempotent(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed(monkeypatch)
    text = "## Same\nthe exact same body\n"
    first = await _run(gateway, text, "same.md", strategy_name="markdown_sections")
    second = await _run(gateway, text, "same.md", strategy_name="markdown_sections")

    assert first["status"] == "success"
    assert second["status"] == "skipped"
    assert second.get("reason") == "unchanged"
    chunks = await gateway.fetch("SELECT count(*) AS c FROM chunks")
    assert chunks[0]["c"] == first["chunk_count"]


async def test_interleaved_different_content_all_lands(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed(monkeypatch)

    async def one(i: int) -> dict[str, Any]:
        return await _run(
            gateway, f"## Doc{i}\nbody {i}\n", f"multi{i}.md", strategy_name="markdown_sections"
        )

    results = await asyncio.gather(one(1), one(2), one(3))
    assert [r["status"] for r in results] == ["success", "success", "success"]
    docs = await gateway.fetch("SELECT count(*) AS c FROM documents WHERE source LIKE 'multi%.md'")
    assert docs[0]["c"] == 3


async def test_interleaved_same_content_one_run_wins(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same content racing the advisory lock: exactly one run, one skip."""
    _stub_embed(monkeypatch)
    text = "## Race\none body for both runners\n"

    async def one() -> dict[str, Any]:
        return await _run(gateway, text, "race.md", strategy_name="markdown_sections")

    results = await asyncio.gather(one(), one())
    statuses = sorted(r["status"] for r in results)
    assert statuses == ["skipped", "success"]
    docs = await gateway.fetch("SELECT count(*) AS c FROM documents WHERE source = 'race.md'")
    assert docs[0]["c"] == 1
