"""The bounded self-heal probe (issue #655 A1): arm, backoff, recover.

The probe re-checks Ollama while the last known state is degraded, on a
fixed exponential backoff, and fires the recovery cycle when the model
answers. An idle server heals with zero traffic.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest

import corpus_kb.degraded_probe as probe_module
from corpus_kb.degraded_probe import (
    DEGRADED_PROBE_FIRST_SECONDS,
    DEGRADED_PROBE_MAX_SECONDS,
    PROBE_TASK_NAME,
    arm_probe,
    still_down_delay,
    stop_probe,
)
from corpus_kb.warm_pass import WarmPassReport


def test_probe_constants_are_fixed() -> None:
    """Fixed constants (owner decision K1: no new config leaf)."""
    assert DEGRADED_PROBE_FIRST_SECONDS == 5.0
    assert DEGRADED_PROBE_MAX_SECONDS == 300.0
    assert probe_module.DEGRADED_PROBE_TIMEOUT_SECONDS == 10.0


def test_still_down_delay_doubles_and_caps() -> None:
    assert still_down_delay(5.0) == 10.0
    assert still_down_delay(160.0) == 300.0
    assert still_down_delay(300.0) == 300.0


async def test_arm_starts_one_named_task_and_second_arm_is_a_noop() -> None:
    assert await stop_probe() is False  # nothing to stop
    assert arm_probe() is True
    task = probe_module._probe_task
    assert task is not None
    assert task.get_name() == PROBE_TASK_NAME
    assert arm_probe() is False, "a running probe makes arming a no-op"
    assert await stop_probe() is True
    assert probe_module._probe_task is None


async def test_probe_fires_cycle_on_recovery_and_exits() -> None:
    """Recovery fires the recovery cycle once, then the probe ends."""
    cycles = {"n": 0}

    async def _up(cfg: dict[str, Any]) -> bool:
        return True

    async def _cycle(cfg: dict[str, Any]) -> WarmPassReport:
        cycles["n"] += 1
        return WarmPassReport(tier2_ran=True)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_ollama_up", _up)
    monkeypatch.setattr(probe_module, "DEGRADED_PROBE_FIRST_SECONDS", 0.01)
    monkeypatch.setattr("corpus_kb.recovery.run_recovery_cycle", _cycle)
    try:
        assert arm_probe() is True
        task = probe_module._probe_task
        assert task is not None
        await asyncio.wait_for(task, 5)
        assert cycles["n"] == 1
    finally:
        monkeypatch.undo()
        await stop_probe()


async def test_probe_keeps_probing_when_the_cycle_stays_degraded() -> None:
    """A tier2-failed recovery pass keeps the probe probing, not exiting."""
    cycles = {"n": 0}

    async def _up(cfg: dict[str, Any]) -> bool:
        return True

    async def _cycle(cfg: dict[str, Any]) -> WarmPassReport:
        cycles["n"] += 1
        return WarmPassReport(tier2_ran=False)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_ollama_up", _up)
    monkeypatch.setattr(probe_module, "DEGRADED_PROBE_FIRST_SECONDS", 0.01)
    monkeypatch.setattr("corpus_kb.recovery.run_recovery_cycle", _cycle)
    try:
        assert arm_probe() is True
        await asyncio.sleep(0.5)
        assert cycles["n"] >= 2, "the probe must not exit while still degraded"
    finally:
        monkeypatch.undo()
        await stop_probe()


async def test_probe_backs_off_while_down() -> None:
    """Check spacing doubles up to the cap while Ollama stays down."""
    checks: list[float] = []
    loop = asyncio.get_running_loop()

    async def _down(cfg: dict[str, Any]) -> bool:
        checks.append(loop.time())
        return False

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_ollama_up", _down)
    # The intervals sit above the ~15.6 ms Windows timer granularity, so a
    # loaded runner cannot tie or invert the growth assertion.
    monkeypatch.setattr(probe_module, "DEGRADED_PROBE_FIRST_SECONDS", 0.05)
    monkeypatch.setattr(probe_module, "DEGRADED_PROBE_MAX_SECONDS", 0.2)
    try:
        assert arm_probe() is True
        await asyncio.sleep(0.9)
    finally:
        monkeypatch.undo()
        await stop_probe()
    assert len(checks) >= 3
    intervals = [b - a for a, b in itertools.pairwise(checks)]
    assert intervals[1] > intervals[0], "the spacing grows"
    assert max(intervals) <= 0.35, "the spacing caps at the max"


async def test_ollama_up_answers_from_the_backend_list() -> None:
    """The recovery test: the backend answers AND lists the configured model."""

    class _Up:
        def list(self) -> dict[str, Any]:
            return {"models": [{"model": "m", "name": "m"}]}

    class _Down:
        def list(self) -> dict[str, Any]:
            raise ConnectionError("refused")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_new_client", lambda url: _Up())
    try:
        assert await probe_module._ollama_up({"embedding": {"model": "m", "base_url": "u"}})
    finally:
        monkeypatch.undo()

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_new_client", lambda url: _Down())
    try:
        assert not await probe_module._ollama_up({"embedding": {"model": "m", "base_url": "u"}})
        assert not await probe_module._ollama_up({"embedding": {"model": "other", "base_url": "u"}})
    finally:
        monkeypatch.undo()

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(probe_module, "_new_client", lambda url: None)
    try:
        assert not await probe_module._ollama_up({"embedding": {"model": "m", "base_url": "u"}})
    finally:
        monkeypatch.undo()
