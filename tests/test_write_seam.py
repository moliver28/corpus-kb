"""F4 seam pins: the write wake lives on ``CorpusApplication.save``.

Every event-producing write in the process crosses that one method, so
one override wakes every projection loop at once. These tests pin:

- the seam behavior: ``save`` sets the wake, after a successful append;
- the lag contract: an in-process write is projected inside a
  runner-relative ratio budget plus a 2500 ms absolute guard;
- the write-site list: the AST scan fails when a new ``.save(`` or
  recorder write appears outside the pinned set (new sites must be
  added here, and they cross the same seam automatically).
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import time
from contextlib import asynccontextmanager
from pathlib import Path
from statistics import median
from typing import Any

import pytest

from corpus_kb.domain.aggregates import Document
from corpus_kb.domain.application import CorpusApplication
from corpus_kb.domain.models import DEFAULT_TENANT_ID
from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.documents_projection import DocumentsProjection
from corpus_kb.projections.event_reader import EventReader
from corpus_kb.projections.wake import get_write_wake, reset_write_wake

TENANT = DEFAULT_TENANT_ID

SRC = Path(__file__).resolve().parents[1] / "src" / "corpus_kb"

#: Every production event-append site: file (posix, under src/corpus_kb)
#: -> number of ``.save(`` call expressions. The receivers are the
#: eventsourcing application (``app``/``self.app``/``handler.app``) or the
#: release EventSink (the same application behind the protocol).
PINNED_SAVE_SITES: dict[str, int] = {
    "domain/application.py": 1,
    "handlers/command_handler.py": 3,
    "handlers/research_handler.py": 9,
    "handlers/delete_audit.py": 1,
    "research/demo.py": 1,
    "research/promote_code.py": 1,
    "research/review_surface.py": 1,
    "research/release/service.py": 7,
}

#: The one recorder-level write API outside the seam, and the only file
#: allowed to call it (bulk-load migration, never a live server).
PINNED_RECORDER_WRITES: dict[str, str] = {"handlers/migrate_events.py": "insert_events"}


class _CountingGateway:
    """SqlGateway fake: records SQL, tracks the checkpoint (real store).

    ``fetchrow`` serves the tracked position, so a processed event never
    re-delivers; every awaited method yields one loop turn. The
    ``documents_inserted`` event is set on the documents upsert, so the
    lag test awaits the projection instead of polling on a timer.
    """

    def __init__(self) -> None:
        self.fetchrow_calls = 0
        self.executed: list[str] = []
        self.documents_inserted = asyncio.Event()
        self._checkpoint_pos = 0

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        return []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.fetchrow_calls += 1
        await asyncio.sleep(0)
        return {"last_sequence": self._checkpoint_pos}

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        text = " ".join(sql.split())
        self.executed.append(text)
        if "projection_checkpoints" in text and args:
            with contextlib.suppress(TypeError, ValueError):
                self._checkpoint_pos = int(args[-1])
        if "INSERT INTO documents" in text:
            self.documents_inserted.set()
        await asyncio.sleep(0)
        return "INSERT 0 1"

    def executemany(self, query: str, args: Any) -> Any:
        raise AssertionError("not used in these tests")

    @asynccontextmanager
    async def transaction(self, tenant_id: str) -> Any:
        yield self


def _sqlite_app(tmp_path: Path) -> CorpusApplication:
    """One CorpusApplication over a fresh SQLite sidecar (tables created)."""
    return CorpusApplication(str(tmp_path / "store.duckdb"), backend="duckdb")


def test_save_overrides_the_seam_with_the_wake() -> None:
    """The CorpusApplication.save override carries the notify call."""
    source = inspect.getsource(CorpusApplication.save)
    assert "notify_write" in source, "the save override lost the write wake"


class _RecorderBridgePool:
    """Pool-shaped fake for the postgres mock engine.

    ``fetch`` bridges to the real SQLite recorder and answers with
    asyncpg-shaped row mappings, so the legacy pool SELECT path decodes
    through the real Mapper exactly as the Postgres engine would.
    """

    def __init__(self, recorder: Any) -> None:
        self._recorder = recorder

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        await asyncio.sleep(0)
        start = int(args[0]) if args else 0
        limit = int(args[1]) if len(args) > 1 else 500
        notifications = self._recorder.select_notifications(
            start=start, limit=limit, inclusive_of_start=False
        )
        return [
            {
                "notification_id": n.id,
                "originator_id": n.originator_id,
                "originator_version": n.originator_version,
                "topic": n.topic,
                "state": n.state,
            }
            for n in notifications
        ]

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        return None

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        return "INSERT 0 1"


def _reader_for_engine(engine: str, app: Any) -> Any:
    """The real EventReader per engine over one real CorpusApplication.

    The events are always WRITTEN through the real recorder; the engine
    switch only changes the READ side: duckdb reads the recorder
    directly, postgres reads the pool SELECT path through the bridge.
    """
    if engine == "postgres":
        return EventReader(
            pool=_RecorderBridgePool(app.recorder), mapper=app.mapper, events_table="stub"
        )
    return EventReader(pool=None, mapper=app.mapper, events_table="stub", recorder=app.recorder)


async def test_save_sets_the_write_wake(tmp_path: Path, reset_wake: None) -> None:
    """One save releases one waiter before save returns."""
    app = _sqlite_app(tmp_path)
    wake = get_write_wake()
    waiter = asyncio.create_task(wake.wait(timeout=2.0))
    await asyncio.sleep(0)

    app.save(Document(tenant_id=TENANT, source="seam.py", source_type="code"))
    fired = bool(await waiter)
    assert fired, "a successful event append did not set the write wake"


_LAG_SAMPLES = 5
_LAG_MAX_RATIO = 2.5
_ABSOLUTE_LAG_GUARD_MS = 2500.0


async def _calibration_ms(app: CorpusApplication, reader: Any, engine: str) -> float:
    """Median ms of one write -> wake -> event-read cycle on this runner.

    The cycle shares the save, wake, and recorder read with the lag path
    but skips projection writes, so runner speed normalizes the ratio and
    a projection regression still stands out.
    """
    samples: list[float] = []
    for index in range(_LAG_SAMPLES):
        wake = get_write_wake()
        waiter = asyncio.create_task(wake.wait(timeout=2.0))
        await asyncio.sleep(0)
        started = time.perf_counter()
        app.save(
            Document(
                tenant_id=TENANT,
                source=f"calibration-{engine}-{index}.py",
                source_type="code",
            )
        )
        if not await waiter:
            raise AssertionError("the calibration write wake never fired")
        wake.consume()
        await reader.read_since(0, 200)
        samples.append((time.perf_counter() - started) * 1000.0)
    return median(samples)


@pytest.mark.parametrize("engine", ["postgres", "duckdb"])
async def test_write_to_projection_lag_within_budget(
    engine: str, tmp_path: Path, reset_wake: None
) -> None:
    """An in-process write is projected inside the ratio and guard budget."""
    app = _sqlite_app(tmp_path)
    gateway = _CountingGateway()
    projection = DocumentsProjection(
        pool=None,
        checkpoint=CheckpointManager(gateway=gateway),
        dlq=DLQHandler(gateway=gateway),
        gateway=gateway,
    )
    reader = _reader_for_engine(engine, app)
    calibration_ms = await _calibration_ms(app, reader, engine)
    task = asyncio.create_task(projection.run(TENANT, reader))
    try:
        while gateway.fetchrow_calls < 1:
            await asyncio.sleep(0.001)
        drain_deadline = time.perf_counter() + 5.0
        while time.perf_counter() < drain_deadline:
            projected = sum("INSERT INTO documents" in sql for sql in gateway.executed)
            if projected >= _LAG_SAMPLES:
                break
            await asyncio.sleep(0.001)
        assert sum("INSERT INTO documents" in sql for sql in gateway.executed) >= _LAG_SAMPLES, (
            "the calibration writes were never projected"
        )
        await asyncio.sleep(0.01)

        lags: list[float] = []
        for index in range(_LAG_SAMPLES):
            gateway.documents_inserted.clear()
            started = time.perf_counter()
            app.save(
                Document(
                    tenant_id=TENANT,
                    source=f"lag-{engine}-{index}.py",
                    source_type="code",
                )
            )
            try:
                await asyncio.wait_for(gateway.documents_inserted.wait(), timeout=2.0)
            except TimeoutError:
                lags.append(float("inf"))
                break
            lags.append((time.perf_counter() - started) * 1000.0)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert lags and all(value != float("inf") for value in lags), "the write was never projected"
    lag_ms = median(lags)
    ratio = lag_ms / calibration_ms
    assert ratio <= _LAG_MAX_RATIO, (
        f"projection lag {lag_ms:.1f} ms is {ratio:.1f}x the {calibration_ms:.1f} ms "
        f"calibration run (ratio budget {_LAG_MAX_RATIO:.1f}x)"
    )
    assert lag_ms <= _ABSOLUTE_LAG_GUARD_MS, (
        f"projection lag {lag_ms:.1f} ms exceeds the {_ABSOLUTE_LAG_GUARD_MS:.0f} ms "
        f"absolute guard (calibration {calibration_ms:.1f} ms)"
    )


def _save_call_counts() -> dict[str, int]:
    """Per-file count of ``.save(`` calls, non-torch receivers, posix keys."""
    counts: dict[str, int] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        hits = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "save":
                continue
            receiver = node.func.value
            torch_receiver = (isinstance(receiver, ast.Name) and receiver.id == "torch") or (
                isinstance(receiver, ast.Attribute) and receiver.attr == "torch"
            )
            if not torch_receiver:
                hits += 1
        if hits:
            counts[path.relative_to(SRC).as_posix()] = hits
    return counts


def test_event_append_sites_are_pinned() -> None:
    """The save-site list matches the pin; new sites must join the seam list."""
    actual = _save_call_counts()
    assert actual == PINNED_SAVE_SITES, (
        f"event-append sites drifted: pinned={PINNED_SAVE_SITES} actual={actual}"
    )


def test_recorder_writes_stay_pinned_to_the_migration() -> None:
    """No recorder-level write API outside the pinned bulk-load path."""
    offenders: dict[str, str] = {}
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for api in PINNED_RECORDER_WRITES.values():
            if api in text and f".{api}(" in text:
                key = path.relative_to(SRC).as_posix()
                if key not in PINNED_RECORDER_WRITES:
                    offenders[key] = api
    assert not offenders, f"recorder writes outside the seam pin: {offenders}"


@pytest.fixture
def reset_wake() -> Any:
    reset_write_wake()
    yield None
    reset_write_wake()
