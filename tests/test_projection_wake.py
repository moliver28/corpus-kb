"""F4 wake-on-write: the projection loops sleep on the write wake.

One ``asyncio.Event`` is set at the one seam every event append crosses
(``CorpusApplication.save``, pinned in ``test_write_seam.py``); the loops
wait on it with a timeout instead of a fixed 1-second poll. The idle
period is the 30-second module constant (``projections.wake.IDLE_WAIT_SECONDS``),
no config leaf.

Done-when pins (design F4):
- a virtual-clock run shows at most 8 SQL reads per 60 idle seconds, on
  both engines (postgres mock + duckdb);
- N writes cause at most N+1 loop passes;
- the documents loop carries the error guard (a failing read no longer
  kills the loop).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

import corpus_kb.projections.documents_projection as documents_projection
import corpus_kb.projections.embed_projection as embed_projection
from corpus_kb.domain.models import DEFAULT_TENANT_ID
from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.documents_projection import DocumentsProjection
from corpus_kb.projections.embed_projection import EmbedChunksProjection
from corpus_kb.projections.event_reader import DomainNotification, EventReader
from corpus_kb.projections.wake import (
    IDLE_WAIT_SECONDS,
    WriteWake,
    notify_write,
    reset_write_wake,
)

TENANT = DEFAULT_TENANT_ID


class _CountingGateway:
    """SqlGateway fake: counts reads, records SQL, tracks the checkpoint.

    ``fetchrow`` serves the tracked checkpoint position (the real store
    does), so a processed batch never re-delivers. Every awaited method
    yields one loop turn, mirroring real I/O suspension.
    """

    def __init__(self) -> None:
        self.fetch_calls = 0
        self.fetchrow_calls = 0
        self.fetchval_calls = 0
        self.executed: list[str] = []
        self._checkpoint_pos = 0

    def reset(self) -> None:
        self.fetch_calls = 0
        self.fetchrow_calls = 0
        self.fetchval_calls = 0
        self.executed.clear()

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        self.fetch_calls += 1
        return []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.fetchrow_calls += 1
        await asyncio.sleep(0)
        return {"last_sequence": self._checkpoint_pos}

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.fetchval_calls += 1
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        text = " ".join(sql.split())
        self.executed.append(text)
        if "projection_checkpoints" in text and args:
            with contextlib.suppress(TypeError, ValueError):
                self._checkpoint_pos = int(args[-1])
        await asyncio.sleep(0)
        return "INSERT 0 1"

    def executemany(self, query: str, args: Any) -> Any:
        raise AssertionError("not used in these tests")

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> Any:
        yield self

    @property
    def reads(self) -> int:
        return self.fetch_calls + self.fetchrow_calls + self.fetchval_calls


class _PostgresPool:
    """Pool-shaped fake for the postgres mock engine."""

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        return []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        return None

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        return "INSERT 0 1"


class _FakeRecorder:
    """ApplicationRecorder-shaped fake for the duckdb engine."""

    def __init__(self) -> None:
        self.select_calls = 0

    def select_notifications(
        self, start: int, limit: int, inclusive_of_start: bool = False
    ) -> list[Any]:
        self.select_calls += 1
        return []


class _CountingReader:
    """Wraps the real EventReader; one counted read per ``read_since``."""

    def __init__(self, reader: EventReader) -> None:
        self._reader = reader
        self.read_since_calls = 0

    async def read_since(self, last_sequence: int, limit: int = 500) -> list[Any]:
        self.read_since_calls += 1
        return await self._reader.read_since(last_sequence, limit)


class _StoreReader:
    """In-memory notification store the N-writes test appends to."""

    def __init__(self) -> None:
        self.items: list[DomainNotification] = []
        self.read_since_calls = 0

    def append(self, notification: DomainNotification) -> None:
        self.items.append(notification)

    async def read_since(self, last_sequence: int, limit: int = 200) -> list[Any]:
        self.read_since_calls += 1
        await asyncio.sleep(0)
        return [n for n in self.items if n.notification_id > last_sequence][:limit]


class _FailingReader:
    """Reads empty; the second read raises once (the error-guard probe)."""

    def __init__(self) -> None:
        self.calls = 0

    async def read_since(self, last_sequence: int, limit: int = 200) -> list[Any]:
        self.calls += 1
        await asyncio.sleep(0)
        if self.calls == 2:
            raise RuntimeError("transient store failure")
        return []


class _FakeEmbedder:
    model = "stub-model"


class _PacedWake:
    """Idle-only wake stub: every wait costs one paced call, never fires."""

    def __init__(self) -> None:
        self.calls = 0

    def consume(self) -> None:
        return None

    async def wait(self, timeout: float | None = None) -> bool:
        self.calls += 1
        await asyncio.sleep(0)
        return False


def _notification(seq: int) -> DomainNotification:
    """One Document.Ingested notification owned by the default tenant."""
    event = SimpleNamespace(
        timestamp=int(time.time()),
        tenant_id=TENANT,
        source="a.py",
        source_type="code",
        file_size=1,
        file_hash=None,
        language=None,
        metadata={},
        title=None,
    )
    return DomainNotification(
        notification_id=seq,
        originator_id=str(uuid4()),
        originator_version=1,
        topic="corpus_kb.domain.aggregates:Document.Ingested",
        event=event,
    )


def _documents_projection(gateway: _CountingGateway) -> DocumentsProjection:
    return DocumentsProjection(
        pool=None,
        checkpoint=CheckpointManager(gateway=gateway),
        dlq=DLQHandler(gateway=gateway),
        gateway=gateway,
    )


def _embed_projection(gateway: _CountingGateway) -> EmbedChunksProjection:
    return EmbedChunksProjection(
        pool=None,
        embedder=_FakeEmbedder(),
        checkpoint=CheckpointManager(gateway=gateway),
        dlq=DLQHandler(gateway=gateway),
        gateway=gateway,
    )


def _reader_for_engine(engine: str, pool: _PostgresPool, recorder: _FakeRecorder) -> Any:
    """The real EventReader per engine, wrapped with a read counter."""
    if engine == "postgres":
        return _CountingReader(EventReader(pool, mapper=object(), events_table="stub_events"))
    return _CountingReader(
        EventReader(pool=None, mapper=object(), events_table="stub_events", recorder=recorder)
    )


async def _drive_idle_window(
    run: Any, wake: _PacedWake, gateway: _CountingGateway, reader: Any
) -> int:
    """Run one projection loop across its first idle waits; count reads.

    The window opens when the loop parks on its first wait and closes at
    the third wait call: two wait cycles = 60 idle seconds at the
    30-second constant. Between park and close the loop makes exactly the
    two post-wait passes.
    """
    task = asyncio.create_task(run(TENANT, reader))
    while wake.calls < 1:
        await asyncio.sleep(0)
    base = gateway.reads + reader.read_since_calls
    while wake.calls < 3:
        await asyncio.sleep(0)
    delta = gateway.reads + reader.read_since_calls - base
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return delta


@pytest.mark.parametrize("engine", ["postgres", "duckdb"])
async def test_idle_sixty_seconds_costs_at_most_eight_reads(
    engine: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Virtual clock: each parked loop costs at most 4 reads per 60 s."""
    gateway = _CountingGateway()
    reader = _reader_for_engine(engine, _PostgresPool(), _FakeRecorder())
    docs_wake = _PacedWake()
    embed_wake = _PacedWake()
    monkeypatch.setattr(documents_projection, "get_write_wake", lambda: docs_wake)
    monkeypatch.setattr(embed_projection, "get_write_wake", lambda: embed_wake)

    docs_reads = await _drive_idle_window(
        _documents_projection(gateway).run, docs_wake, gateway, reader
    )
    gateway.reset()
    reader.read_since_calls = 0
    embed_reads = await _drive_idle_window(
        _embed_projection(gateway).run, embed_wake, gateway, reader
    )
    assert docs_reads <= 4, f"documents loop idle reads per 60 s: {docs_reads}"
    assert embed_reads <= 4, f"embed loop idle reads per 60 s: {embed_reads}"
    assert docs_reads + embed_reads <= 8, "both parked loops together exceed the idle budget"


async def test_n_writes_cause_at_most_n_plus_one_passes(reset_wake: None) -> None:
    """Five in-process writes wake the loop; passes stay under N+1.

    The idle timeout stays at the real 30 s constant, so every projected
    insert is proof the wake fired: nothing here waits it out.
    """
    gateway = _CountingGateway()
    reader = _StoreReader()
    task = asyncio.create_task(_documents_projection(gateway).run(TENANT, reader))
    while reader.read_since_calls < 1:
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.02)
    passes_before = gateway.fetchrow_calls

    writes = 5
    for seq in range(1, writes + 1):
        reader.append(_notification(seq))
        notify_write()
    deadline = time.monotonic() + 2.0
    inserts = 0
    while time.monotonic() < deadline:
        inserts = sum("INSERT INTO documents" in sql for sql in gateway.executed)
        if inserts >= writes:
            break
        await asyncio.sleep(0.001)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert inserts == writes, "every write is projected inside the deadline"
    passes = gateway.fetchrow_calls - passes_before
    assert passes <= writes + 1, f"{writes} writes took {passes} loop passes"


async def test_documents_loop_survives_a_reader_error(
    monkeypatch: pytest.MonkeyPatch, reset_wake: None
) -> None:
    """The error guard: a failing read logs and retries, never kills the loop."""
    monkeypatch.setattr(documents_projection, "ERROR_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr("corpus_kb.projections.wake.IDLE_WAIT_SECONDS", 0.02)
    gateway = _CountingGateway()
    reader = _FailingReader()
    task = asyncio.create_task(_documents_projection(gateway).run(TENANT, reader))
    await asyncio.sleep(0.3)
    alive = not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert alive, "the documents loop died on a reader error"
    assert reader.calls >= 3, "the loop kept reading after the error"


def test_idle_period_is_thirty_seconds_module_constant() -> None:
    """The idle period is the design's 30 s constant, not a config leaf."""
    assert IDLE_WAIT_SECONDS == 30.0


def test_write_wake_notify_wakes_one_waiter() -> None:
    """One notify releases one waiter and reports a write-caused wake."""
    wake = WriteWake()
    loop = asyncio.new_event_loop()

    async def scenario() -> bool:
        task = asyncio.create_task(wake.wait(timeout=1.0))
        await asyncio.sleep(0)
        wake.notify()
        return bool(await task)

    try:
        assert loop.run_until_complete(scenario()) is True
    finally:
        loop.close()


def test_write_wake_wait_times_out_and_reports_idle() -> None:
    """A quiet period times out and reports idle (no write)."""
    wake = WriteWake()
    loop = asyncio.new_event_loop()

    async def scenario() -> bool:
        return await wake.wait(timeout=0.01)

    try:
        assert loop.run_until_complete(scenario()) is False
    finally:
        loop.close()


@pytest.fixture
def reset_wake() -> Any:
    reset_write_wake()
    yield None
    reset_write_wake()
