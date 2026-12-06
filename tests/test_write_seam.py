"""F4 seam pins: the write wake lives on ``CorpusApplication.save``.

Every event-producing write in the process crosses that one method, so
one override wakes every projection loop at once. These tests pin:

- the seam behavior: ``save`` sets the wake, after a successful append;
- the lag contract: an in-process write is projected in under 100 ms;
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
    re-delivers; every awaited method yields one loop turn.
    """

    def __init__(self) -> None:
        self.fetchrow_calls = 0
        self.executed: list[str] = []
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


async def test_save_sets_the_write_wake(tmp_path: Path, reset_wake: None) -> None:
    """One save releases one waiter before save returns."""
    app = _sqlite_app(tmp_path)
    wake = get_write_wake()
    waiter = asyncio.create_task(wake.wait(timeout=2.0))
    await asyncio.sleep(0)

    app.save(Document(tenant_id=TENANT, source="seam.py", source_type="code"))
    fired = bool(await waiter)
    assert fired, "a successful event append did not set the write wake"


async def test_write_to_projection_lag_under_100ms(tmp_path: Path, reset_wake: None) -> None:
    """An in-process write is projected in under 100 ms (design F4)."""
    app = _sqlite_app(tmp_path)
    gateway = _CountingGateway()
    projection = DocumentsProjection(
        pool=None,
        checkpoint=CheckpointManager(gateway=gateway),
        dlq=DLQHandler(gateway=gateway),
        gateway=gateway,
    )
    reader = EventReader(pool=None, mapper=app.mapper, events_table="stub", recorder=app.recorder)
    task = asyncio.create_task(projection.run(TENANT, reader))
    while gateway.fetchrow_calls < 1:
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.01)

    start = time.perf_counter()
    app.save(Document(tenant_id=TENANT, source="lag.py", source_type="code"))
    deadline = start + 2.0
    while time.perf_counter() < deadline:
        if any("INSERT INTO documents" in sql for sql in gateway.executed):
            break
        await asyncio.sleep(0.001)
    lag_ms = (time.perf_counter() - start) * 1000
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert any("INSERT INTO documents" in sql for sql in gateway.executed), (
        "the write was never projected"
    )
    assert lag_ms < 100.0, f"projection lag {lag_ms:.1f} ms exceeds the 100 ms bound"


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
