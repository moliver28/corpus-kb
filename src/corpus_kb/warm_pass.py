"""The tiered warm pass (moving-parts design F5(i), owner decision E4).

After bind, ONE background pass runs once:

- Tier 1, always: open the shared embedder client (the F5(a) pool) and
  run the capability probes.
- Tier 2, only when a serving backend already lists the configured
  model: one ping embed. Zero bytes download; the weights are the
  backend's RAM, not ours.
- Tier 3, never: no pull, and no weights this process would hold —
  those stay first-use with the F5(b) idle unload.

The design's Tier 1 also names an import prewarm of the hot path (the
move-A seam, W2-r). It is DEFERRED, not silently dropped: measured on
the reference laptop, importing the unstructured chain into this
process costs +116.5 MiB of RESIDENT RAM at idle (server tree 127.9 ->
244.4 MiB), which breaks the gated ``idle_tree_rss_bytes_max`` ceiling,
and a ceiling never rises. The first ingest keeps the W2-r lazy import
until the coordinator picks a shape that fits the F0 budget.

CPU after the pass is zero: the pass terminates, and the F4 idle
machinery keeps its read budget (the extended virtual-clock test proves
the budget holds with the pass present). The pass never raises; every
degraded tier leaves one honest note.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from corpus_kb.rag.keep_alive import resolve_keep_alive

logger = logging.getLogger(__name__)

#: Whole-pass budget in seconds (bounded, per decision E4).
WARM_PASS_BUDGET_SECONDS = 60.0

#: Bound on the tier-2 ping embed alone (a cold model load on the
#: backend can take seconds; the pass must never hang start).
TIER2_TIMEOUT_SECONDS = 30.0

#: The task name (one warm task per server process).
TASK_NAME = "corpus-kb-warm-pass"

#: Minimum seconds between degraded-serve warm passes (degraded program
#: W9a-4). One module timestamp per process gates re-fires, so a query
#: storm cannot spawn a warm storm. No config leaf (K1).
WARM_DEGRADED_INTERVAL_SECONDS = 300.0

# Monotonic timestamp of the last degraded-serve fire; None never fired.
_last_degraded_fire: float | None = None

# Monotonic timestamp of the proved model lane; None means the server
# still serves degraded (Wave 0c readiness flip). One warm mechanism
# writes it: the recovery cycle, after tier 2 pings the model.
_model_lane_ready_since: float | None = None


@dataclass
class WarmPassReport:
    """What the pass did, for the log line and the F0 evidence."""

    seconds: float = 0.0
    tier2_ran: bool = False
    errors: list[str] = field(default_factory=list)


async def _installed_ids() -> set[str]:
    """The capability probe: what is present locally (models, extras)."""
    from corpus_kb.models.ops import installed_ids

    return await installed_ids()


def _new_client(base_url: str) -> Any:
    """The F5(a) pool is the one client source (one per base URL)."""
    from corpus_kb.ollama_pool import client_for

    return client_for(base_url)


async def run_warm_pass(cfg: dict[str, Any]) -> WarmPassReport:
    """Run the tiered warm pass once. Never raises."""
    started = time.monotonic()
    report = WarmPassReport()
    try:
        report.tier2_ran = await asyncio.wait_for(_run_tiers(cfg, report), WARM_PASS_BUDGET_SECONDS)
    except TimeoutError:
        report.errors.append(
            f"warm pass stopped at its {WARM_PASS_BUDGET_SECONDS:.0f} second budget"
        )
    except Exception as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
    report.seconds = time.monotonic() - started
    logger.info(
        "Warm pass done in %.1f s; tier 2 %s.",
        report.seconds,
        "ran" if report.tier2_ran else "skipped",
    )
    return report


async def _run_tiers(cfg: dict[str, Any], report: WarmPassReport) -> bool:
    """Tier 1 always; tier 2 only when the backend lists the model."""
    tier2 = False
    try:
        await _installed_ids()
    except Exception as exc:
        report.errors.append(f"capability probes: {type(exc).__name__}: {exc}")

    embedding = cfg.get("embedding", {}) or {}
    base_url = str(embedding.get("base_url", "http://127.0.0.1:11434"))
    model = str(embedding.get("model", ""))
    try:
        client = _new_client(base_url)
    except Exception as exc:
        report.errors.append(f"embedder client: {type(exc).__name__}: {exc}")
        return tier2
    if client is None:
        return tier2

    listed = await _backend_models(client, report)
    if model and model in listed:
        # Issue #810: a bare ping holds nothing — the resolved keep-alive
        # (config override -> probe binding -> omit) rides the ping too.
        tier2 = await _ping_embed(client, model, report, resolve_keep_alive(cfg, None))
    return tier2


async def _backend_models(client: Any, report: WarmPassReport) -> set[str]:
    """The tags a SERVING backend lists (empty when nothing answers)."""
    try:
        response = await asyncio.to_thread(client.list)
    except Exception as exc:
        report.errors.append(f"serving backend check: {type(exc).__name__}: {exc}")
        return set()
    models = getattr(response, "models", None)
    if models is None and isinstance(response, dict):
        models = response.get("models")
    tags: set[str] = set()
    for row in models or []:
        tag = getattr(row, "model", None) or getattr(row, "name", None)
        if tag is None and isinstance(row, dict):
            tag = row.get("model") or row.get("name")
        if isinstance(tag, str):
            tags.add(tag)
    return tags


async def _ping_embed(
    client: Any, model: str, report: WarmPassReport, keep_alive: str | None
) -> bool:
    """One tiny embed so the backend's RAM holds the weights (tier 2)."""
    try:
        await asyncio.wait_for(
            asyncio.to_thread(
                lambda: client.embed(model=model, input=["ping"], keep_alive=keep_alive)
            ),
            TIER2_TIMEOUT_SECONDS,
        )
        return True
    except Exception as exc:
        report.errors.append(f"ping embed: {type(exc).__name__}: {exc}")
        return False


def start_warm_pass(cfg: dict[str, Any]) -> asyncio.Task[WarmPassReport] | None:
    """The one background warm task (call once, after bind)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return loop.create_task(run_warm_pass(cfg), name=TASK_NAME)


def mark_model_lane_ready() -> float | None:
    """Record the readiness flip: the warm pass proved the model answers.

    The recovery cycle calls this after tier 2 ping-embeds the configured
    model. Idempotent: the first proof wins, so the recorded flip time
    never moves backwards. Returns the recorded timestamp.
    """
    global _model_lane_ready_since
    if _model_lane_ready_since is None:
        _model_lane_ready_since = time.monotonic()
        logger.info("The model lane is warm; the server serves full mode.")
    return _model_lane_ready_since


def model_lane_ready_since() -> float | None:
    """The monotonic time the model lane proved ready; None = degraded."""
    return _model_lane_ready_since


def reset_model_lane_ready() -> None:
    """Clear the readiness record (the tests' seam; never called at boot)."""
    global _model_lane_ready_since
    _model_lane_ready_since = None


def warm_on_degraded() -> bool:
    """Start the warm pass after a degraded query serve (W9a-4).

    The third trigger on the ONE warm mechanism: a query embed fast-fail
    or a dead-Ollama answer still serves lexically, and this pass warms
    the configured host in the background. At most one fire per
    ``WARM_DEGRADED_INTERVAL_SECONDS`` per process. Returns True when a
    pass started. Never raises into the request path: a failure here is
    a ``False``, never an exception.
    """
    global _last_degraded_fire
    with contextlib.suppress(Exception):
        # A1 (issue #655): every degraded signal arms the idle self-heal
        # probe, throttled or not. Arming never raises into the request.
        from corpus_kb.degraded_probe import arm_probe

        arm_probe()
    now = time.monotonic()
    if _last_degraded_fire is not None and (
        now - _last_degraded_fire < WARM_DEGRADED_INTERVAL_SECONDS
    ):
        return False
    try:
        from corpus_kb.config import load_config

        task = start_warm_pass(load_config())
    except Exception:
        return False
    if task is None:
        return False
    _last_degraded_fire = now
    return True


async def stop_warm_pass(task: asyncio.Task[WarmPassReport] | None) -> bool:
    """Cancel the warm task and wait for it. Safe on None."""
    if task is None:
        return False
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return True
