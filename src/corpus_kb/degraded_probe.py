"""The bounded background self-heal probe (issue #655, owner decision K1).

The warm pass fires at server start and when a degraded query is served
(``warm_on_degraded``), throttled to one fire per five minutes. Between
fires, an idle server whose last known state is degraded never re-checks
Ollama, so it stays degraded until traffic returns. This probe closes
that gap: while the state is degraded, it re-checks Ollama on a fixed
exponential backoff (5 s first, 300 s cap, no config leaf), and on
recovery it fires the recovery cycle (warm pass, then the re-embed
drain).

An idle server heals with zero traffic.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from corpus_kb.warm_pass import WarmPassReport, _backend_models, _new_client

logger = logging.getLogger(__name__)

#: Seconds before the first re-check after a degraded signal (fixed).
DEGRADED_PROBE_FIRST_SECONDS = 5.0

#: Cap on the re-check spacing (fixed; = WARM_DEGRADED_INTERVAL_SECONDS).
DEGRADED_PROBE_MAX_SECONDS = 300.0

#: Wall-clock bound on one Ollama re-check (fixed).
DEGRADED_PROBE_TIMEOUT_SECONDS = 10.0

#: The task name (one probe task per process).
PROBE_TASK_NAME = "corpus-kb-degraded-probe"

# The one probe task per process; None means no probe runs.
_probe_task: asyncio.Task[None] | None = None


async def _ollama_up(cfg: dict[str, Any]) -> bool:
    """True when the backend answers and lists the configured model.

    A refused connection or a missing model both count as still
    degraded: the probe keeps backing off until a human fixes the cause
    and the model answers. Never raises.
    """
    embedding = cfg.get("embedding", {}) or {}
    base_url = str(embedding.get("base_url", "http://localhost:11434"))
    model = str(embedding.get("model", ""))
    try:
        client = _new_client(base_url)
        if client is None:
            return False
        listed = await asyncio.wait_for(
            _backend_models(client, WarmPassReport()),
            DEGRADED_PROBE_TIMEOUT_SECONDS,
        )
    except Exception:
        return False
    return bool(model) and model in listed


async def _probe_loop() -> None:
    """Re-check Ollama on the fixed backoff until it answers (issue #655 A1)."""
    delay = DEGRADED_PROBE_FIRST_SECONDS
    while True:
        await asyncio.sleep(delay)
        if not await _ollama_up(_load_cfg()):
            delay = still_down_delay(delay)
            continue
        logger.info(
            "Ollama answers again; the recovery cycle (warm pass and re-embed drain) starts."
        )
        from corpus_kb.recovery import run_recovery_cycle

        report = await run_recovery_cycle(_load_cfg())
        if report.tier2_ran:
            return
        # Still degraded (the warm pass could not ping the model): keep
        # probing on the grown delay. The cycle's aftermath tried to arm
        # this same probe; arming is a no-op while this task runs.
        delay = still_down_delay(delay)


def still_down_delay(delay: float) -> float:
    """The next backoff: double, capped at the fixed max."""
    return min(delay * 2.0, DEGRADED_PROBE_MAX_SECONDS)


def _load_cfg() -> dict[str, Any]:
    """The fresh config at check time (host and model may be edited)."""
    from corpus_kb.config import load_config

    return load_config()


def arm_probe() -> bool:
    """Record the degraded signal and start the probe if none runs.

    Idempotent: one probe task per process; a call while the probe runs
    is a no-op. Returns True when a probe task was newly started. Never
    raises into the caller.
    """
    global _probe_task
    task = _probe_task
    if task is not None and not task.done():
        return False
    _probe_task = None
    try:
        loop = asyncio.get_running_loop()
        _probe_task = loop.create_task(_probe_loop(), name=PROBE_TASK_NAME)
        return True
    except RuntimeError:
        return False


async def stop_probe() -> bool:
    """Cancel the probe task and wait for it. Safe when none runs."""
    global _probe_task
    task = _probe_task
    _probe_task = None
    if task is None:
        return False
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return True
