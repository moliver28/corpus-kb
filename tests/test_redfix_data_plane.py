"""Regression tests for REDFIX-D data-plane findings (RB-07..RB-11).

Covers:
- RB-07: DuckDB FTS indexes ``context_blurb`` and rebuilds when the blurb
  or text changes with a stable row count; columns match the Postgres
  lexical expression.
- RB-08: NFC and NFD spellings share one ingest/chunk/content identity,
  the MinHash tokenizer is Unicode-aware, and classification labels merge.
- RB-09: seed files are regular-file checked and capped at 1 MiB with a
  typed error (a FIFO returns immediately).
- RB-10: the DuckDB migrator maps connect lock failures through
  ``map_connect_error`` with a bounded retry.
- RB-11: concurrent ``ensure_fts_index`` callers converge on one index.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

import duckdb

from corpus_kb._setup import duckdb_connect as duckdb_connect_module
from corpus_kb._setup.migrate import run_duckdb_migrations
from corpus_kb.classification import seeds
from corpus_kb.errors import DatabaseUnavailableError, ValidationError
from corpus_kb.extraction import ExtractStats
from corpus_kb.handlers.query_vector_rows import fts_vector_expression
from corpus_kb.ingestion.dedup import _word_set
from corpus_kb.storage.document_content_sha import compute_content_sha
from corpus_kb.storage.duckdb_fts import FTS_CHUNK_COLUMNS, ensure_fts_index
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.utils.text_identity import normalize_text

TENANT = "00000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"
CHUNK = "c0000000-0000-0000-0000-000000000001"
DIMS = 2560
NFC_TEXT = "caf\u00e9 na\u00efve r\u00e9sum\u00e9"
CONFIG: dict[str, Any] = {
    "database": {"backend": "duckdb"},
    "embedding": {"model": "stub-embed", "dimensions": DIMS},
    "graph": {"extract_entities": False},
    "ingest": {"contextualize": {"enabled": False}},
    "extraction": {"backend": "regex"},
    "statements": {"enabled": False},
}


async def _gateway(tmp_path: Path) -> DuckDbGateway:
    db = tmp_path / "redfix.duckdb"
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    return await DuckDbGateway.connect(str(db))


async def _insert_chunk(
    gateway: DuckDbGateway,
    *,
    text: str = "ordinary body words",
    blurb: str = "zebra unique blurb term",
) -> None:
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type) VALUES (?, ?, ?, ?)",
        DOC,
        TENANT,
        "d.md",
        "text",
    )
    await gateway.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text, context_blurb)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        CHUNK,
        TENANT,
        DOC,
        0,
        text,
        blurb,
    )


async def _lexical_ids(gateway: DuckDbGateway, term: str) -> list[str]:
    rows = await gateway.fetch(
        "SELECT chunks.chunk_id::text AS chunk_id FROM ("
        " SELECT chunk_id, fts_main_chunks.match_bm25(chunk_id, $1) AS score FROM chunks"
        ") scored JOIN chunks ON scored.chunk_id = chunks.chunk_id"
        " WHERE scored.score IS NOT NULL ORDER BY chunks.chunk_id",
        term,
    )
    return [str(row["chunk_id"]) for row in rows]


async def test_duckdb_fts_indexes_context_blurb_and_rebuilds_on_change(tmp_path: Path) -> None:
    gateway = await _gateway(tmp_path)
    try:
        await _insert_chunk(gateway)
        assert await ensure_fts_index(gateway) is True
        assert await _lexical_ids(gateway, "ordinary") == [CHUNK]
        assert await _lexical_ids(gateway, "zebra") == [CHUNK]

        await gateway.execute(
            "UPDATE chunks SET context_blurb = ? WHERE chunk_id = ?",
            "walrus unique blurb term",
            CHUNK,
        )
        assert await ensure_fts_index(gateway) is True
        assert await _lexical_ids(gateway, "zebra") == []
        assert await _lexical_ids(gateway, "walrus") == [CHUNK]

        await gateway.execute(
            "UPDATE chunks SET text = ? WHERE chunk_id = ?", "newterm body words", CHUNK
        )
        assert await ensure_fts_index(gateway) is True
        assert await _lexical_ids(gateway, "walrus") == [CHUNK]
        assert await _lexical_ids(gateway, "newterm") == [CHUNK]
        assert await ensure_fts_index(gateway) is False
    finally:
        await gateway.close()


def test_duckdb_fts_columns_match_the_postgres_fts_expression() -> None:
    expression = fts_vector_expression(False)
    assert FTS_CHUNK_COLUMNS == ("text", "context_blurb")
    for column in FTS_CHUNK_COLUMNS:
        assert f"chunks.{column}" in expression


async def test_concurrent_ensure_fts_index_converges(tmp_path: Path) -> None:
    gateway = await _gateway(tmp_path)
    try:
        await _insert_chunk(gateway)
        for _ in range(3):
            with contextlib.suppress(duckdb.CatalogException):
                await gateway.execute("PRAGMA drop_fts_index('main.chunks')")
            results = await asyncio.gather(*(ensure_fts_index(gateway) for _ in range(3)))
            assert all(isinstance(item, bool) for item in results)
            assert sum(results) == 1
            assert await _lexical_ids(gateway, "ordinary") == [CHUNK]
    finally:
        await gateway.close()


def _stub_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_embed(
        chunks: list[Any],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = [1.0] + [0.0] * (DIMS - 1)
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    async def fake_extract(
        chunks: list[Any],
        ontology: Any,
        source_document_id: str,
        config: dict[str, Any],
        pool: Any = None,
    ) -> tuple[list[Any], list[Any], str, ExtractStats]:
        return [], [], "stub", ExtractStats(backend="stub")

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


async def test_nfc_nfd_share_ingest_chunk_and_content_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_stages(monkeypatch)
    nfc = unicodedata.normalize("NFC", NFC_TEXT)
    nfd = unicodedata.normalize("NFD", NFC_TEXT)
    assert nfc != nfd
    assert normalize_text(nfd) == nfc
    assert ingest_common._sha256(nfc) == ingest_common._sha256(nfd)
    assert compute_content_sha(nfc) == compute_content_sha(nfd)

    gateway = await _gateway(tmp_path)
    try:
        first = await ingest_common.run_pipeline(
            nfc, "text", "a.txt", CONFIG, gateway, TENANT, strategy_name="default"
        )
        second = await ingest_common.run_pipeline(
            nfd, "text", "b.txt", CONFIG, gateway, TENANT, strategy_name="default"
        )
        assert first["status"] == "success"
        assert second["status"] == "skipped"
        assert str(second["document_id"]) == str(first["document_id"])
        assert await gateway.fetchval("SELECT count(*) FROM documents") == 1
        assert await gateway.fetchval("SELECT count(*) FROM chunks") == 1
        sha_row = await gateway.fetchrow(
            "SELECT content_sha FROM document_content_sha WHERE doc_id = $1",
            str(first["document_id"]),
        )
        assert sha_row is not None
        assert sha_row["content_sha"] == compute_content_sha(nfc)
        chunk_row = await gateway.fetchrow("SELECT chunk_hash FROM chunks")
        assert chunk_row is not None
        assert chunk_row["chunk_hash"] == ingest_common._sha256(nfc)
    finally:
        await gateway.close()


def test_unicode_dedup_tokenizer_handles_nfc_nfd_and_cjk() -> None:
    nfc = unicodedata.normalize("NFC", NFC_TEXT)
    nfd = unicodedata.normalize("NFD", NFC_TEXT)
    assert _word_set(nfc) == _word_set(nfd) == {"caf\u00e9", "na\u00efve", "r\u00e9sum\u00e9"}
    assert _word_set("\u8fd9\u662f\u5b8c\u5168\u76f8\u540c\u7684\u6bb5\u843d\u3002")


def test_classification_labels_nfc_nfd_are_one_class(tmp_path: Path) -> None:
    nfc = "caf\u00e9"
    nfd = unicodedata.normalize("NFD", nfc)
    path = tmp_path / "seeds.json"
    path.write_text(
        json.dumps(
            [
                {"chunk_id": "00000000-0000-0000-0000-000000000001", "label": nfc},
                {"chunk_id": "00000000-0000-0000-0000-000000000002", "label": nfd},
                {"chunk_id": "00000000-0000-0000-0000-000000000003", "label": nfc},
            ]
        ),
        encoding="utf-8",
    )
    seed_set = seeds.parse_seed_file(str(path))
    assert seed_set.classes == [nfc]
    assert {label for _chunk_id, label in seed_set.pairs} == {nfc}


def test_seed_file_rejects_oversize_and_non_regular(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (seeds.MAX_SEED_FILE_BYTES + 1))
    with pytest.raises(seeds.SeedFileRejectedError) as big_exc:
        seeds.parse_seed_file(str(big))
    assert isinstance(big_exc.value, ValueError)
    assert isinstance(big_exc.value, ValidationError)
    assert "1 MiB" in str(big_exc.value)

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "seed.fifo"
        os.mkfifo(fifo)
        started = time.monotonic()
        with pytest.raises(seeds.SeedFileRejectedError) as fifo_exc:
            seeds.parse_seed_file(str(fifo))
        assert time.monotonic() - started < 2.0
        assert "not a regular file" in str(fifo_exc.value)


def test_duckdb_migrator_connect_retries_lock_then_maps_typed_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def locked(path: str) -> Any:
        calls.append(path)
        raise duckdb.IOException(
            'IO Error: Could not set lock on file "x.duckdb": Conflicting lock is held'
        )

    monkeypatch.setattr(duckdb_connect_module, "DUCKDB_CONNECT_ATTEMPTS", 3)
    monkeypatch.setattr(duckdb_connect_module, "DUCKDB_CONNECT_INITIAL_DELAY", 0.0)
    monkeypatch.setattr(duckdb_connect_module, "DUCKDB_CONNECT_MAX_DELAY", 0.0)
    monkeypatch.setattr(duckdb, "connect", locked)
    with pytest.raises(DatabaseUnavailableError) as excinfo:
        duckdb_connect_module.connect_duckdb_for_migration("x.duckdb")
    assert len(calls) == 3
    assert "Another program is using this database file" in excinfo.value.remediation


def test_concurrent_duckdb_migrations_converge(tmp_path: Path) -> None:
    db = tmp_path / "race.duckdb"
    dsn = duckdb_path_to_conn_string(db)
    script = (
        "import sys;"
        "from corpus_kb._setup.migrate import run_duckdb_migrations;"
        "r=run_duckdb_migrations(sys.argv[1]);"
        "print(len(r.applied_now))"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, dsn],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outputs = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
        outputs.append(int(out.strip()))
    assert sorted(outputs) == [0, outputs[0] + outputs[1]]
    assert outputs[0] + outputs[1] > 0
