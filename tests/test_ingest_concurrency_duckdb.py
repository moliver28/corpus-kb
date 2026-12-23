"""``ingestion.concurrency`` through the REAL directory-ingest walk.

The unit file pins the cap arithmetic (``file_ingest_concurrency``:
pool size - 2, floor 1, DuckDbGateway pinned serial) over fake pools;
nothing proved that a bounded-parallel directory ingest actually lands
every file on a real backend. This file walks a directory of N unique
files through :func:`ingest_tools.ingest_directory` (embed/extract
stubbed, the shared doubles):

- DuckDB: every file lands despite the serial cap (concurrency 1);
- the envelope counts every file and the stored documents match.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.tools.ingest_tools import ingest_directory
from corpus_kb.utils.models import Chunk

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
FILE_COUNT = 5
TOTAL_FILES = 6  # FILE_COUNT .md books + one .txt the walk skips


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
        "ingestion": {"concurrency": 4},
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


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "concurrency.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def test_directory_walk_lands_every_file_under_the_serial_cap(
    gw: DuckDbGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_stages(monkeypatch)
    run = uuid.uuid4().hex[:8]
    directory = tmp_path / f"batch-{run}"
    directory.mkdir()
    names = [f"book-{i}-{run}.md" for i in range(FILE_COUNT)]
    for i, name in enumerate(names):
        (directory / name).write_text(
            f"# Book {i}\n\nUnique sentinel {run} number {i} for the walk.\n",
            encoding="utf-8",
        )
    (directory / "notes.txt").write_text("unsupported extension stays skipped", encoding="utf-8")

    envelope = await ingest_directory(str(directory), gw, _config(), TENANT)
    assert envelope["status"] == "success", envelope
    assert envelope["files_processed"] == TOTAL_FILES
    assert len(envelope["results"]) == TOTAL_FILES
    assert all(r["status"] in ("success", "partial") for r in envelope["results"]), envelope

    stored = await gw.fetch(
        "SELECT d.source FROM documents d WHERE d.tenant_id = $1 AND d.source LIKE $2",
        TENANT,
        f"%{run}.md",
    )
    # Path(...).name is the platform's own separator rule: the stored source
    # keeps the walk's native separators ("/" on POSIX, "\\" on Windows).
    assert {Path(r["source"]).name for r in stored} == set(names), (
        "every file must land under the concurrency cap"
    )
