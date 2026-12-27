"""Async ingest runs (issue #716): the run-id contract, one shared handler.

``wait: false`` on the direct ingest ops (text/file/directory/url) starts
the pipeline as a background task and answers
``{"status": "accepted"}`` with a run id. ``ingest_run_status`` polls one
run to its final envelope. The registry is process-local memory: the
server surfaces (HTTP, socket, MCP-in-daemon) share it; a restart forgets
runs, and the poll answers that honestly. The pipeline runs through the
off-loop CPU seam (tools/pipeline/off_loop.py), so a background run never
stalls the loop while it parses.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.contracts.model import DEFAULT_TENANT_ID
from corpus_kb.errors import InternalError, NotFoundError

logger = logging.getLogger(__name__)

ACCEPTED = "accepted"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"

# Bounded registry: the finished-run cache holds the final envelopes of the
# last MAX_FINISHED finished runs; older ones fall off (honest not-found).
MAX_FINISHED = 256


@dataclass
class IngestRun:
    """One accepted async ingest run and its final envelope when done."""

    run_id: str
    state: str = ACCEPTED
    result: dict[str, Any] | None = None
    created: str = ""
    # Tenant attribution for the audit trail; not a filter today (the
    # registry is process-local), pinned here for the ledger parity story.
    tenant_id: str = ""
    error: str | None = field(default=None)


_RUNS: OrderedDict[str, IngestRun] = OrderedDict()

# Live run tasks (the asyncio GC footgun guard); entries drop on completion.
_TASKS: set[asyncio.Task[None]] = set()


def _evict_finished() -> None:
    """Drop the oldest finished runs past MAX_FINISHED."""
    finished = [(key, run) for key, run in _RUNS.items() if run.state in (SUCCEEDED, FAILED)]
    overflow = len(finished) - MAX_FINISHED
    for key, _run in finished[: max(overflow, 0)]:
        _RUNS.pop(key, None)


def _remember(run: IngestRun) -> None:
    _RUNS[run.run_id] = run
    _RUNS.move_to_end(run.run_id)
    _evict_finished()


def snapshot(run_id: str) -> IngestRun | None:
    """One run's registry record, or None (also the restart story)."""
    return _RUNS.get(run_id)


def _failure_frame(exc: BaseException) -> str:
    """One line naming the failure class and its reason (never empty)."""
    reason = str(exc).strip()
    return f"{type(exc).__name__}: {reason}" if reason else type(exc).__name__


async def _isolate_failure(
    factory: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Await one ingest arm; keep non-Exception BaseExceptions in the worker.

    Ordinary ``Exception`` failures (typed CorpusError included) pass
    through unchanged, so the error taxonomy keeps its status. A
    non-Exception ``BaseException`` such as ``SystemExit(127)`` raised
    inside a dependency must not escape a task: asyncio re-raises it out
    of the event loop and ends the server process silently (#775). It
    becomes a typed InternalError naming the original class and reason;
    the original is logged with its traceback so the bug stays visible.
    """
    try:
        return await factory()
    except (Exception, asyncio.CancelledError, KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException as exc:
        frame = _failure_frame(exc)
        logger.error("Ingest pipeline stopped by %s", frame, exc_info=exc)
        raise InternalError(f"The ingest pipeline stopped: {frame}.") from exc


async def _execute(run: IngestRun, factory: Callable[[], Awaitable[dict[str, Any]]]) -> None:
    """Run the pipeline task body: record state, never leak an exception."""
    run.state = RUNNING
    try:
        run.result = await factory()
        run.state = SUCCEEDED if str(run.result.get("status")) in ("success", "partial") else FAILED
    except (asyncio.CancelledError, KeyboardInterrupt, GeneratorExit):
        raise
    except BaseException as exc:
        run.state = FAILED
        run.error = _failure_frame(exc)
        run.result = {"status": "error", "message": run.error}
        isolated = not isinstance(exc, Exception)
        logger.warning(
            "Async ingest run %s failed: %s",
            run.run_id,
            run.error,
            exc_info=exc if isolated else None,
        )


async def start_ingest_run(factory: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Register a run, schedule it, and answer the accepted envelope.

    The task boundary is the crash isolation: an exception inside the run
    lands in the run record (honest failure envelope), never in the
    caller's request and never as an unretrieved task exception.
    """
    from datetime import UTC, datetime
    from uuid import uuid4

    run = IngestRun(run_id=uuid4().hex, tenant_id="", created=datetime.now(UTC).isoformat())
    _remember(run)

    async def runner() -> None:
        await _execute(run, factory)

    # Hold the task reference so garbage collection cannot kill the run
    # mid-flight (the asyncio GC footgun); the done-callback drops it.
    task = asyncio.ensure_future(runner())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return {"status": "accepted", "run_id": run.run_id}


async def ingest_run_status(
    run_id: str,
    pg_pool: asyncpg.Pool | None = None,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Read one run: state plus the final envelope once it finished.

    Unknown ids raise NotFoundError — a fresh server process forgets its
    runs by design, and the remediation says so.
    """
    run = _RUNS.get(run_id)
    if run is None:
        raise NotFoundError(
            f"No ingest run {run_id} on this server. Runs live in server "
            "memory; a restart forgets them. Re-run the ingest."
        )
    return {
        "status": "success",
        "run_id": run.run_id,
        "state": run.state,
        "result": run.result,
    }


async def maybe_async_run(
    wait: bool, factory: Callable[[], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """The ops' wait seam: inline when waiting, a background run when not."""

    async def isolated() -> dict[str, Any]:
        return await _isolate_failure(factory)

    if wait:
        return await isolated()
    return await start_ingest_run(isolated)


__all__ = [
    "ACCEPTED",
    "FAILED",
    "RUNNING",
    "SUCCEEDED",
    "ingest_run_status",
    "maybe_async_run",
    "snapshot",
    "start_ingest_run",
]
