"""The background model-lane wiring's unit surface (Wave 0c).

The full wiring composition runs in the real-boot fixtures (parity,
upload, spa mount); these tests cover the lane's own control paths:
the honest failure branch, the cancellation contract, the loop-less
start, and both shutdown branches of ``stop_lane_or_projections``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from corpus_kb import server_wiring_lane as lane
from corpus_kb.domain.application import reset_app


@pytest.fixture
def _lane_env(tmp_path: Path) -> dict[str, Any]:
    """A scratch conn string; the cached app drops after the test."""
    yield {"conn_str": f"duckdb:///{(tmp_path / 'lane.duckdb').as_posix()}"}
    reset_app()


async def test_lane_failure_degrades_honestly_and_sets_wired(
    _lane_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wiring failure is one log line: no raise, degraded continues."""
    services: dict[str, Any] = {"gateway": None}

    async def _boom(cfg: dict[str, Any], gateway: Any) -> Any:
        raise RuntimeError("no model lane on this machine")

    monkeypatch.setattr(lane, "_wire_full_handlers", _boom)
    wired = asyncio.Event()
    await lane.wire_model_lane({}, None, _lane_env["conn_str"], services, wired)
    assert wired.is_set()
    assert services["app"] is not None, "the app is the lane's first wiring step"
    assert services["gateway"] is None, "a failed lane leaves the services honest"


async def test_lane_cancellation_stops_and_reraises(
    _lane_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling the lane during wiring re-raises through the task."""
    services: dict[str, Any] = {}
    wired = asyncio.Event()

    async def _hang(cfg: dict[str, Any], gateway: Any) -> Any:
        await asyncio.sleep(60)
        raise AssertionError("never reached")

    monkeypatch.setattr(lane, "_wire_full_handlers", _hang)
    task = asyncio.create_task(
        lane.wire_model_lane({}, None, _lane_env["conn_str"], services, wired)
    )
    await asyncio.sleep(0.05)
    assert wired.is_set() is False, "a wiring in progress has not flipped the event"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert wired.is_set(), "the finally clause still marks the attempt settled"


def test_start_model_lane_without_a_loop_sets_wired() -> None:
    """No running loop: the lane reports None and marks wired directly."""
    wired = asyncio.Event()
    assert lane.start_model_lane({}, None, "duckdb:///lane.duckdb", {}, wired) is None
    assert wired.is_set()


async def test_stop_lane_wiring_cancels_a_live_task() -> None:
    """A live lane task cancels cleanly; None is a no-op."""
    assert await lane.stop_lane_wiring(None) is False
    task = asyncio.create_task(asyncio.sleep(60))
    assert await lane.stop_lane_wiring(task) is True
    assert task.cancelled()


async def test_stop_lane_or_projections_cancels_the_projections() -> None:
    """Without a lane, the two projection tasks cancel the pre-0c way."""

    async def _run() -> None:
        await asyncio.sleep(60)

    projection = asyncio.create_task(_run())
    docs = asyncio.create_task(_run())
    await lane.stop_lane_or_projections(None, projection, docs)
    assert projection.cancelled()
    assert docs.cancelled()
    await lane.stop_lane_or_projections(None, None, None)


async def test_stop_lane_or_projections_prefers_the_lane() -> None:
    """With a lane, the projection handles stay untouched (the lane owns them)."""

    async def _run() -> None:
        await asyncio.sleep(60)

    async def _lane() -> None:
        await asyncio.sleep(60)

    lane_task = asyncio.create_task(_lane())
    projection = asyncio.create_task(_run())
    await lane.stop_lane_or_projections(lane_task, projection, None)
    assert lane_task.cancelled()
    assert projection.cancelled() is False
    projection.cancel()
    with pytest.raises(asyncio.CancelledError):
        await projection
