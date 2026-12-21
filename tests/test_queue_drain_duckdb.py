"""The queue worker drain loop against the REAL DuckDB queue tables.

The unit files pin the claim/heartbeat/attempt ladder over a fake pool
and the parity legs run only enqueue/status on a real file; the drain
loop itself never touched a real store. This file runs the full loop on
a migrated tmp ``.duckdb`` — enqueue, claim, heartbeat, settle, retry:

- a real file drains to ``done`` and its chunks land through the real
  pipeline (embed/extract stubbed, the test_ingest_duckdb doubles);
- the worker knobs (poll_seconds/stale_lease_seconds/max_attempts) ride
  the ``queue:`` config block the wiring reads;
- a missing file fails, consumes one attempt, and returns to pending
  until the cap lands it on ``failed`` with the real retry SQL;
- a drained queue stops with zero claimed rows (idempotent second pass).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.queue.worker import QueueWorker
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.tools.queue_tools import queue_enqueue
from corpus_kb.utils.models import Chunk

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
BOOK_TEXT = "Queue drain probe: the worker stores this document end to end."


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(STUB_DIMS)]


def _worker_config() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
        "queue": {
            "autorun": False,
            "poll_seconds": 20,
            "stale_lease_seconds": 600,
            "max_attempts": 3,
        },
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
    path = tmp_path / "queue-drain.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


def _worker(gateway: DuckDbGateway, config: dict[str, Any] | None = None) -> QueueWorker:
    return QueueWorker(
        pool=gateway,
        tenant_id=TENANT,
        config=config if config is not None else _worker_config(),
    )


async def _row_state(gateway: DuckDbGateway, queue_id: str) -> dict[str, Any]:
    row = await gateway.fetchrow(
        "SELECT status, attempts FROM ingest_queue WHERE id = $1", queue_id
    )
    assert row is not None, "the queued row must exist"
    return {"status": row["status"], "attempts": int(row["attempts"])}


async def test_a_real_file_drains_to_done_and_stores(
    gw: DuckDbGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_stages(monkeypatch)
    book = tmp_path / "book.md"
    book.write_text(BOOK_TEXT, encoding="utf-8")
    enqueued = await queue_enqueue(gw, _worker_config(), TENANT, path=str(book))
    assert enqueued["status"] == "queued"
    queue_id = str(enqueued["queue_id"])

    report = await _worker(gw).drain_once()
    assert [o.status for o in report.outcomes] == ["done"], [o.detail for o in report.outcomes]
    state = await _row_state(gw, queue_id)
    assert state["status"] == "done"

    rows = await gw.fetch(
        "SELECT c.text FROM chunks c"
        " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
        " WHERE c.tenant_id = $1 AND d.source LIKE '%book.md'",
        TENANT,
    )
    assert rows, "the drained book must store its chunks through the real pipeline"
    assert any("Queue drain probe" in r["text"] for r in rows)


async def test_a_missing_file_climbs_the_attempt_ladder_to_failed(
    gw: DuckDbGateway, tmp_path: Path
) -> None:
    missing = str(tmp_path / "no-such-book.md")
    enqueued = await queue_enqueue(gw, _worker_config(), TENANT, path=missing)
    queue_id = str(enqueued["queue_id"])

    first = await _worker(gw).drain_once()
    assert [o.status for o in first.outcomes] == ["pending"], [o.detail for o in first.outcomes]
    state = await _row_state(gw, queue_id)
    assert state["attempts"] == 1
    assert state["status"] == "pending", "one failure must keep the row retryable"

    second = await _worker(gw).drain_once()
    # One attempt per pass: the same pass may not re-claim a row its own
    # loop just released (the FakeQueuePool watermark contract).
    assert [o.status for o in second.outcomes] == ["pending"], [o.detail for o in second.outcomes]
    state = await _row_state(gw, queue_id)
    assert state["attempts"] == 2
    assert state["status"] == "pending"

    third = await _worker(gw).drain_once()
    assert [o.status for o in third.outcomes] == ["failed"]
    state = await _row_state(gw, queue_id)
    assert state["attempts"] == 3
    assert state["status"] == "failed"


async def test_max_attempts_cap_lands_the_row_on_failed(gw: DuckDbGateway, tmp_path: Path) -> None:
    config = _worker_config()
    config["queue"]["max_attempts"] = 1
    missing = str(tmp_path / "capped-book.md")
    enqueued = await queue_enqueue(gw, config, TENANT, path=missing)
    queue_id = str(enqueued["queue_id"])

    await _worker(gw, config).drain_once()
    state = await _row_state(gw, queue_id)
    assert state["attempts"] == 1
    assert state["status"] == "failed", "the attempt cap must fail the row, not retry"


async def test_a_drained_queue_stops_claiming(gw: DuckDbGateway, tmp_path: Path) -> None:
    book = tmp_path / "one-book.md"
    book.write_text(BOOK_TEXT, encoding="utf-8")
    await queue_enqueue(gw, _worker_config(), TENANT, path=str(book))
    worker = _worker(gw)
    first = await worker.drain_once()
    assert [o.status for o in first.outcomes] == ["done"]
    second = await worker.drain_once()
    assert second.outcomes == [], "a drained queue must claim nothing on the next pass"


async def test_autorun_on_drains_the_real_gateway(
    gw: DuckDbGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """queue.autorun: true starts one drain task over the real DuckDB file.

    The lifecycle fakes live in tests/test_queue_worker_autorun.py; this
    leg wires the ON flag to the real gateway, watches one book settle to
    done, and stops the task cleanly. OFF starts nothing (pinned there).
    """
    import asyncio

    from corpus_kb.queue.autorun import start_queue_autorun

    _stub_stages(monkeypatch)
    book = tmp_path / "autorun-book.md"
    book.write_text(BOOK_TEXT, encoding="utf-8")
    config = _worker_config()
    config["queue"] = {"autorun": True, "poll_seconds": 0.01}
    enqueued = await queue_enqueue(gw, config, TENANT, path=str(book))
    queue_id = str(enqueued["queue_id"])

    assert start_queue_autorun(gw, _worker_config()) is None  # flag off
    handle = start_queue_autorun(gw, config)
    assert handle is not None
    state = await _row_state(gw, queue_id)
    try:
        for _ in range(600):
            state = await _row_state(gw, queue_id)
            if state["status"] == "done":
                break
            await asyncio.sleep(0.02)
        assert state["status"] == "done", f"autorun never settled the row: {state}"
        assert any(
            "Queue drain probe" in r["text"]
            for r in await gw.fetch(
                "SELECT c.text FROM chunks c"
                " JOIN documents d ON d.doc_id = c.doc_id AND d.tenant_id = c.tenant_id"
                " WHERE c.tenant_id = $1 AND d.source LIKE '%autorun-book.md'",
                TENANT,
            )
        )
    finally:
        await handle.stop()
    assert handle.task.done()
    assert handle.task.exception() is None
