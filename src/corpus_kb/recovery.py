"""The recovery cycle: warm pass, then drain-or-probe (issues #655 A1/A2).

``server_wiring.run_all`` composes one background cycle task instead of
the bare warm pass. The cycle has two triggers:

- server start (``start_recovery``),
- probe recovery (``degraded_probe._probe_loop``).

A degraded query serve (``warm_pass.warm_on_degraded``) fires the bare
warm pass and arms the probe, so the cycle still picks the recovery up.

One warm pass runs first. When the pass proves the model answers (tier 2
ran), the cycle drains the degraded/stale re-embed backlog ONCE and logs
the honest summary. When the pass cannot prove the model (tier 2
skipped), the cycle arms the bounded self-heal probe, so an idle server
heals with zero traffic.

Layering: this module is the composition seam the ask names. The drain
call sits here, NOT inside storage and NOT inside the warm pass, so
``handlers -> warm_pass`` never drags the tools chain into the request
path; only this root composition module imports the tools layer.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from corpus_kb.degraded_probe import arm_probe, stop_probe
from corpus_kb.warm_pass import WarmPassReport, mark_model_lane_ready, run_warm_pass, stop_warm_pass

if TYPE_CHECKING:
    import asyncpg

    from corpus_kb.storage.gateway import SqlGateway

logger = logging.getLogger(__name__)

#: The composed task name (one cycle task per boot).
RECOVERY_TASK_NAME = "corpus-kb-recovery-cycle"

# The store bound at boot; the probe-fired cycle reuses it for the drain
# (the probe signal path carries no store). None means no drain runs
# and the cycle says so honestly.
_registered_store: asyncpg.Pool | SqlGateway | None = None


async def run_recovery_cycle(
    cfg: dict[str, Any], store: asyncpg.Pool | SqlGateway | None = None
) -> WarmPassReport:
    """One warm pass, then the aftermath: drain when ready, arm the probe when not.

    ``store`` defaults to the store bound at boot. ``run_warm_pass``
    never raises; the drain never raises either, so this coroutine is
    safe to run as a bare background task.
    """
    if store is None:
        store = _registered_store
    report = await run_warm_pass(cfg)
    if report.tier2_ran:
        # The readiness flip (Wave 0c): the model proved itself, so the
        # server upgrades from lexical-only degraded to full mode.
        mark_model_lane_ready()
        await _drain_backlog(store, cfg)
    else:
        arm_probe()
    return report


async def _drain_backlog(
    store: asyncpg.Pool | SqlGateway | None,
    cfg: dict[str, Any],
) -> None:
    """Drain the re-embed backlog once and log the honest summary.

    Best effort by contract: a drain failure is one honest log line,
    never an exception into the cycle.
    """
    if store is None:
        logger.warning(
            "No store is bound, so the re-embed drain cannot run. "
            "Start the server normally and the next ready warm pass drains."
        )
        return
    logger.info("The warm pass is ready, so the re-embed drain starts.")
    try:
        from corpus_kb.tools.ingest_reembed import reembed_degraded

        summary = await reembed_degraded(store, cfg)
        logger.info("Re-embed drain summary: %s", summary)
    except Exception as exc:
        logger.error("Re-embed drain failed: %s: %s", type(exc).__name__, exc)


def start_recovery(
    cfg: dict[str, Any], store: asyncpg.Pool | SqlGateway | None = None
) -> asyncio.Task[WarmPassReport] | None:
    """The one background recovery cycle (call once, after bind).

    Returns None when no loop runs (the same contract ``start_warm_pass``
    has). The cycle never raises, so the bare task needs no done-callback
    error logging.
    """
    global _registered_store
    _registered_store = store
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return loop.create_task(run_recovery_cycle(cfg, store), name=RECOVERY_TASK_NAME)


async def stop_recovery(task: asyncio.Task[WarmPassReport] | None) -> bool:
    """Cancel the cycle task and the probe; wait for both. Safe on None."""
    stopped = await stop_warm_pass(task)
    await stop_probe()
    return stopped
