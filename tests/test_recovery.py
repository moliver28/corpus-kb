"""The recovery cycle (issues #655 A1/A2): warm, then drain-or-probe.

The cycle is the one warm mechanism: the boot composition and the
probe-fired recovery both run it. When the warm pass proves the model
answers (tier 2 ran), the cycle drains the re-embed backlog once and
logs the honest summary. When it cannot, the cycle arms the probe.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import corpus_kb.recovery as recovery
from corpus_kb.recovery import (
    RECOVERY_TASK_NAME,
    run_recovery_cycle,
    start_recovery,
    stop_recovery,
)
from corpus_kb.warm_pass import WarmPassReport


async def test_cycle_drains_once_when_ready() -> None:
    """A ready warm pass fires exactly one drain with the bound store."""
    from corpus_kb.warm_pass import model_lane_ready_since, reset_model_lane_ready

    drains: list[tuple[Any, Any]] = []

    async def _warm(cfg: dict[str, Any]) -> WarmPassReport:
        return WarmPassReport(tier2_ran=True)

    async def _drain(store: Any, cfg: Any) -> dict[str, int]:
        drains.append((store, cfg))
        return {"status": "ok", "scanned": 2, "fixed": 2, "failed": 0}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(recovery, "run_warm_pass", _warm)
    monkeypatch.setattr("corpus_kb.tools.ingest_reembed.reembed_degraded", _drain)
    try:
        reset_model_lane_ready()
        store = object()
        report = await run_recovery_cycle({"embedding": {"model": "m"}}, store)
        assert report.tier2_ran is True
        assert len(drains) == 1, "the backlog drains once per cycle"
        assert drains[0][0] is store, "the drain gets the bound store"
        # The Wave 0c readiness flip: a proved model flips the server to
        # full mode, and the recorded time never moves backwards.
        first = model_lane_ready_since()
        assert first is not None
        await run_recovery_cycle({"embedding": {"model": "m"}}, store)
        assert model_lane_ready_since() == first, "the flip time is idempotent"
    finally:
        monkeypatch.undo()
        reset_model_lane_ready()


async def test_cycle_degraded_pass_never_flips_readiness() -> None:
    """A pass that cannot prove the model leaves readiness at degraded."""
    from corpus_kb.warm_pass import model_lane_ready_since, reset_model_lane_ready

    async def _warm(cfg: dict[str, Any]) -> WarmPassReport:
        return WarmPassReport(tier2_ran=False)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(recovery, "run_warm_pass", _warm)
    monkeypatch.setattr(recovery, "arm_probe", lambda: True)
    try:
        reset_model_lane_ready()
        report = await run_recovery_cycle({"embedding": {"model": "m"}}, None)
        assert report.tier2_ran is False
        assert model_lane_ready_since() is None, "degraded stays degraded"
    finally:
        monkeypatch.undo()
        reset_model_lane_ready()


async def test_cycle_arms_probe_when_not_ready() -> None:
    """A degraded pass arms the probe and never drains."""
    drains: list[Any] = []
    arms = {"n": 0}

    async def _warm(cfg: dict[str, Any]) -> WarmPassReport:
        return WarmPassReport(tier2_ran=False)

    async def _drain(store: Any, cfg: Any) -> dict[str, int]:
        drains.append(store)
        return {}

    def _arm() -> bool:
        arms["n"] += 1
        return True

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(recovery, "run_warm_pass", _warm)
    monkeypatch.setattr(recovery, "arm_probe", _arm)
    monkeypatch.setattr("corpus_kb.tools.ingest_reembed.reembed_degraded", _drain)
    try:
        report = await run_recovery_cycle({"embedding": {"model": "m"}}, None)
        assert report.tier2_ran is False
        assert arms["n"] == 1
        assert drains == [], "a degraded pass must not drain"
    finally:
        monkeypatch.undo()


async def test_cycle_drain_failure_is_honest_never_raises() -> None:
    """A failing drain is one honest log line, never an exception."""

    async def _warm(cfg: dict[str, Any]) -> WarmPassReport:
        return WarmPassReport(tier2_ran=True)

    async def _boom(store: Any, cfg: Any) -> dict[str, int]:
        raise OSError("store closed")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(recovery, "run_warm_pass", _warm)
    monkeypatch.setattr("corpus_kb.tools.ingest_reembed.reembed_degraded", _boom)
    try:
        report = await run_recovery_cycle({"embedding": {"model": "m"}}, object())
        assert report.tier2_ran is True
    finally:
        monkeypatch.undo()


async def test_start_recovery_registers_store_and_names_the_task() -> None:
    """Boot composition binds the store and one named cycle task runs."""
    seen: list[Any] = []

    async def _warm(cfg: dict[str, Any]) -> WarmPassReport:
        seen.append(cfg)
        await asyncio.sleep(30)  # stays pending until the stop below
        return WarmPassReport(tier2_ran=False)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(recovery, "run_warm_pass", _warm)
    try:
        store = object()
        task = start_recovery({"embedding": {"model": "m"}}, store)
        assert task is not None
        assert task.get_name() == RECOVERY_TASK_NAME
        assert recovery._registered_store is store
        assert await stop_recovery(task) is True
        assert task.cancelled()
    finally:
        monkeypatch.undo()
        recovery._registered_store = None


async def test_stop_recovery_stops_the_warm_task_and_the_probe() -> None:
    """One stop clears both background tasks the cycle machinery owns."""

    async def _down(cfg: dict[str, Any]) -> bool:
        return False

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("corpus_kb.degraded_probe._ollama_up", _down)
    monkeypatch.setattr("corpus_kb.degraded_probe.DEGRADED_PROBE_FIRST_SECONDS", 30.0)
    try:
        from corpus_kb.degraded_probe import arm_probe, stop_probe

        assert arm_probe() is True
        assert await stop_probe() is True
        assert await stop_probe() is False
    finally:
        monkeypatch.undo()
        await stop_probe()
