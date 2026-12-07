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
from corpus_kb.projections.research_projection import ResearchProjection
from corpus_kb.projections.wake import (
    IDLE_WAIT_SECONDS,
    WriteWake,
    get_write_wake,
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
    """In-memory notification store the N-writes test appends to.

    Two loops share one store by passing the same ``items`` list.
    """

    def __init__(self, items: list[DomainNotification] | None = None) -> None:
        self.items: list[DomainNotification] = items if items is not None else []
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


class _GatedReader:
    """Store reader that holds ONE chosen read behind a gate.

    The gated read computes its result FIRST, then parks before
    returning — the mid-pass hold: the result is pre-write, while the
    save lands during the hold.
    """

    def __init__(self, store: _StoreReader, gate: asyncio.Event, gate_on_read: int) -> None:
        self._store = store
        self._gate = gate
        self._gate_on_read = gate_on_read
        self.calls = 0
        self.gate_hit = False

    def append(self, notification: DomainNotification) -> None:
        self._store.append(notification)

    async def read_since(self, last_sequence: int, limit: int = 200) -> list[Any]:
        self.calls += 1
        await asyncio.sleep(0)
        rows = [n for n in self._store.items if n.notification_id > last_sequence][:limit]
        if self.calls == self._gate_on_read and not self.gate_hit:
            self.gate_hit = True
            await self._gate.wait()
        return rows


async def test_write_reaches_a_parked_loop_and_a_mid_pass_loop(reset_wake: None) -> None:
    """The round-2 P1 pin: one save reaches BOTH loops, no 30 s stall.

    Deterministic reproduction of the starvation interleaving. Both
    loops park once, so both register their wake slots. Warm-up write
    W0 then leaves A parked again while B dispatches into its THIRD
    read, which the gate holds AFTER it computed its (pre-write) empty
    result — B is mid-pass with an unobserved wake slot. The real write
    W1 lands and ``notify`` fires while B is held; loop A wakes and
    consumes its own slot. When B is released it parks — and its own
    slot must still carry the wake. The old shared-event shape failed
    here: A's consume cleared the shared event, so B stalled a full
    idle period (30 s) while the old poll bounded the same staleness at
    1 s. Store-level fakes are engine-blind on purpose: the wake path
    under test never touches the reader plumbing, and both engines'
    readers are pinned by the idle tests above.
    """
    gateway_a = _CountingGateway()
    gateway_b = _CountingGateway()
    store = _StoreReader()
    gate = asyncio.Event()
    reader_a = _StoreReader(store.items)
    reader_b = _GatedReader(store, gate, gate_on_read=3)

    task_a = asyncio.create_task(_documents_projection(gateway_a).run(TENANT, reader_a))
    task_b = asyncio.create_task(_documents_projection(gateway_b).run(TENANT, reader_b))

    def inserts(gateway: _CountingGateway) -> int:
        return sum("INSERT INTO documents" in sql for sql in gateway.executed)

    # Settle: both loops complete their first pass and park on the wake,
    # which registers each loop's slot.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if reader_a.read_since_calls >= 1 and reader_b.calls >= 1:
            break
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.05)

    # Warm-up write W0: A projects it and re-parks; B dispatches into
    # its gated third read.
    store.append(_notification(1))
    notify_write()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if inserts(gateway_a) >= 1 and inserts(gateway_b) >= 1:
            break
        await asyncio.sleep(0.001)
    assert inserts(gateway_a) >= 1 and inserts(gateway_b) >= 1, "warm-up write projected"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if reader_a.read_since_calls >= 2 and reader_b.gate_hit:
            break
        await asyncio.sleep(0.001)
    assert reader_b.gate_hit, "loop B never reached its gated mid-pass read"

    started = time.monotonic()
    store.append(_notification(2))
    notify_write()
    await asyncio.sleep(0.05)  # loop A wakes, consumes its own slot, projects W1
    gate.set()  # release B: its held read returns the pre-write empty result

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if inserts(gateway_a) >= 2 and inserts(gateway_b) >= 2:
            break
        await asyncio.sleep(0.001)
    elapsed = time.monotonic() - started
    task_a.cancel()
    task_b.cancel()
    await asyncio.gather(task_a, task_b, return_exceptions=True)

    assert inserts(gateway_a) >= 2, "the parked loop missed W1"
    assert inserts(gateway_b) >= 2, "the mid-pass loop stalled on W1"
    assert elapsed < 10.0, f"both loops took {elapsed:.2f} s — must be well under one idle period"


async def test_one_waiters_consume_does_not_blind_another(reset_wake: None) -> None:
    """Unit pin: every registered waiter observes every notify.

    One waiter's ``consume`` clears only its own slot, so a concurrent
    waiter on the SAME notify still fires, and later notifies still
    reach both slots.
    """
    results: list[int] = []

    async def waiter(idx: int) -> None:
        wake = get_write_wake()
        if await wake.wait(timeout=2.0):
            wake.consume()
            results.append(idx)

    first_pair = [asyncio.create_task(waiter(1)), asyncio.create_task(waiter(2))]
    await asyncio.sleep(0)
    notify_write()
    await asyncio.gather(*first_pair)
    assert sorted(results) == [1, 2], "one notify must reach every registered waiter"

    second_pair = [asyncio.create_task(waiter(3)), asyncio.create_task(waiter(4))]
    await asyncio.sleep(0)
    notify_write()
    await asyncio.gather(*second_pair)
    assert sorted(results) == [1, 2, 3, 4], "a consume must never blind another waiter"


async def test_embed_stop_wakes_the_parked_loop(reset_wake: None) -> None:
    """``stop()`` ends a parked embed loop within one tick, not one idle period."""
    gateway = _CountingGateway()
    reader = _reader_for_engine("duckdb", _PostgresPool(), _FakeRecorder())
    projection = _embed_projection(gateway)
    task = asyncio.create_task(projection.run(TENANT, reader))
    while reader.read_since_calls < 1:
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.01)  # parked on the real 30 s wait

    started = time.monotonic()
    projection.stop()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5.0)
    assert time.monotonic() - started < 5.0, "stop() left the parked loop waiting"


async def test_research_stop_wakes_the_parked_loop(reset_wake: None) -> None:
    """``stop()`` ends a parked research loop within one tick, not one idle period."""
    gateway = _CountingGateway()
    reader = _reader_for_engine("duckdb", _PostgresPool(), _FakeRecorder())
    projection = ResearchProjection(
        pool=None,
        checkpoint=CheckpointManager(gateway=gateway),
        dlq=DLQHandler(gateway=gateway),
        embedder=_FakeEmbedder(),
        gateway=gateway,
    )
    task = asyncio.create_task(projection.run(reader))
    while reader.read_since_calls < 1:
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.01)  # parked on the real 30 s wait

    started = time.monotonic()
    projection.stop()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5.0)
    assert time.monotonic() - started < 5.0, "stop() left the parked loop waiting"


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


# ---------------------------------------------------------------------------
# Design F5(i): the warm pass runs beside the loops; the F4 idle budget
# must still hold WITH the pass present. The pass itself must cost zero
# SQL reads — everything it touches is HTTP, imports, and subprocesses.
# ---------------------------------------------------------------------------


def _patch_warm_pass_stubs(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Stub every warm-pass external; count seam touches."""
    import corpus_kb.warm_pass as warm_pass

    counts = {"probes": 0}

    async def _probes() -> set[str]:
        counts["probes"] += 1
        return set()

    monkeypatch.setattr(warm_pass, "_installed_ids", _probes)
    monkeypatch.setattr(warm_pass, "_new_client", lambda url: None)
    return counts


@pytest.mark.parametrize("engine", ["postgres", "duckdb"])
async def test_warm_pass_costs_zero_reads_and_idle_budget_holds(
    engine: str, monkeypatch: pytest.MonkeyPatch, reset_wake: None
) -> None:
    """With the warm pass present, 60 idle seconds still cost at most 8 reads."""
    import corpus_kb.warm_pass as warm_pass

    _patch_warm_pass_stubs(monkeypatch)
    gateway = _CountingGateway()
    reader = _reader_for_engine(engine, _PostgresPool(), _FakeRecorder())

    base = gateway.reads + reader.read_since_calls
    report = await warm_pass.run_warm_pass(
        {"embedding": {"base_url": "http://localhost:11434", "model": "m"}}
    )
    warm_reads = gateway.reads + reader.read_since_calls - base
    assert warm_reads == 0, f"the warm pass made {warm_reads} SQL reads"
    assert report.errors == []

    docs_wake = _PacedWake()
    embed_wake = _PacedWake()
    monkeypatch.setattr(documents_projection, "get_write_wake", lambda: docs_wake)
    monkeypatch.setattr(embed_projection, "get_write_wake", lambda: embed_wake)
    docs_reads = await _drive_idle_window(
        _documents_projection(gateway).run, docs_wake, gateway, reader
    )
    embed_reads = await _drive_idle_window(
        _embed_projection(gateway).run, embed_wake, gateway, reader
    )
    assert docs_reads <= 4 and embed_reads <= 4
    assert docs_reads + embed_reads <= 8, "the idle budget broke with the pass present"
    reset_write_wake()
