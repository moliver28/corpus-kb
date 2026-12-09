"""Issue #716 B1.1: the partition CPU stage runs off the event loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools.pipeline import plan as plan_module
from corpus_kb.tools.pipeline.off_loop import resolve_and_build


@pytest.fixture
async def migrated_gateway(tmp_path: Path) -> AsyncIterator[DuckDbGateway]:
    """A migrated tmp .duckdb gateway (the test_ingest_duckdb pattern)."""
    pytest.importorskip("duckdb")  # the validation-gate CI job installs no extras
    path = tmp_path / "off-loop.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


def test_plan_pins_the_one_seam() -> None:
    """run_pipeline routes the CPU stages through the off_loop seam."""
    source = Path(plan_module.__file__).read_text(encoding="utf-8")
    assert "from .off_loop import resolve_and_build, to_thread" in source
    assert "await to_thread(chunks_from_plan" in source


async def _loop_probe() -> None:
    """Two timer yields: only a live loop completes this."""
    await asyncio.sleep(0.01)
    await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_partition_stage_leaves_the_event_loop(
    migrated_gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()

    def blocking_build(*args: object) -> object:
        started.set()
        release.wait(timeout=10)
        return resolve_and_build(*args)

    calls: list[str] = []

    async def probe_seam(fn, /, *args):
        calls.append(getattr(fn, "__name__", str(fn)))
        return await asyncio.to_thread(fn, *args)

    monkeypatch.setattr(plan_module, "to_thread", probe_seam)
    monkeypatch.setattr(plan_module, "resolve_and_build", blocking_build)

    task = asyncio.ensure_future(
        plan_module.run_pipeline(
            "parity body text for the off-loop proof.",
            "text",
            "probe.txt",
            {"graph": {"extract_entities": False}},
            migrated_gateway,
            is_file=False,
        )
    )

    # The CPU stage parks on its worker thread before it finishes.
    assert await asyncio.wait_for(asyncio.to_thread(started.wait, 1.0), 2.0)

    # While it is parked, the loop still serves a two-timer probe task.
    await asyncio.wait_for(_loop_probe(), 2.0)

    release.set()
    result = await asyncio.wait_for(task, 60)
    assert result["status"] in ("success", "partial"), result
    # The probe seam saw both CPU stages go through to_thread.
    assert "blocking_build" in calls
    assert "chunks_from_plan" in calls
