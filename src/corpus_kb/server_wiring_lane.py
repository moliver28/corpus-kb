"""The background model-lane wiring (latency pass Wave 0c).

``startup_duckdb`` binds and serves lexical-only degraded FIRST: the
fast lane wires the gateway, the lexical query stack, and the HTTP
surface, and the server serves while this module wires the model lane
in the background. The lane swaps the full handler stack in through the
existing ``set_*`` seams, starts the projections, initializes the RAG
mirror, and sets the ``lane_wired`` event.

Readiness flips to full mode later, when the warm pass proves the model
(``warm_pass.mark_model_lane_ready``); the envelope honesty keys never
change. A lane wiring failure logs one honest line and the server stays
in degraded mode — bind never breaks because the lane stumbled.

The Postgres path keeps its single-phase startup: its services dict
carries no ``lane_task`` key, so ``run_all`` starts the projections
directly, unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from corpus_kb.dimensions import NOMIC_EMBEDDING_DIMENSIONS

logger = logging.getLogger(__name__)

#: The one lane task per server process.
LANE_TASK_NAME = "corpus-kb-model-lane"


async def wire_model_lane(
    cfg: dict[str, Any],
    gateway: Any,
    conn_str: str,
    services: dict[str, Any],
    wired: asyncio.Event,
) -> None:
    """Wire the full stack behind a serving server, then watch the projections.

    The coroutine is safe as a bare background task: a wiring failure is
    one error line and the server keeps serving the fast lane; cancelling
    it stops the projection run tasks it started. The eventsourcing app
    is the lane's first step (the fast lane never constructs it), and
    the services placeholders fill as the lane wires.
    """
    projection_tasks: list[asyncio.Task[object]] = []
    try:
        services["app"] = _build_event_app(conn_str)
        handlers = await _wire_full_handlers(cfg, gateway)
        services["router_handler"] = handlers.router_handler
        projections = await _wire_projections(gateway, services["app"], handlers.embedder)
        services["embed_projection"] = projections["embed_projection"]
        services["docs_projection"] = projections["docs_projection"]
        services["event_reader"] = projections["event_reader"]
        await _init_rag_backend(cfg, gateway, handlers.embedder, services)
        projection_tasks = _start_projections(projections)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(
            "The model lane wiring failed; the server serves lexical-only. %s: %s",
            type(exc).__name__,
            exc,
        )
        return
    finally:
        wired.set()
    logger.info("The model lane is wired; full search serves in place.")
    try:
        await asyncio.gather(*projection_tasks)
    except asyncio.CancelledError:
        for task in projection_tasks:
            task.cancel()
        await _gather_cancelled(projection_tasks)
        raise


def _build_event_app(conn_str: str) -> Any:
    """The eventsourcing app on the SQLite sidecar (the lane's first step).

    The sidecar file sits BESIDE the analytics database — never the
    analytics file itself. get_app derives the name from the same
    connection string the gateway opened, so a verified migrate plus a
    backend flip reopens the SAME store.
    """
    from corpus_kb.domain.application import get_app

    return get_app(conn_str, backend="duckdb")


def _start_projections(projections: dict[str, Any]) -> list[asyncio.Task[object]]:
    """Run the embed and documents projections (the run_all duckdb shape)."""
    from uuid import UUID

    from corpus_kb.contracts.model import DEFAULT_TENANT_ID

    default_tenant = UUID(DEFAULT_TENANT_ID)
    return [
        asyncio.create_task(
            projections["embed_projection"].run(default_tenant, projections["event_reader"]),
            name="embed-projection",
        ),
        asyncio.create_task(
            projections["docs_projection"].run(default_tenant, projections["event_reader"]),
            name="documents-projection",
        ),
    ]


async def _wire_full_handlers(cfg: dict[str, Any], gateway: Any) -> Any:
    """The full handler stack (the pre-0c ``_wire_handlers`` shape)."""
    from corpus_kb.server_wiring_duckdb import wire_handlers_full

    return await wire_handlers_full(cfg, gateway)


async def _wire_projections(gateway: Any, app: Any, embedder: Any) -> dict[str, Any]:
    """The projections, their reader, and the checkpoint/DLQ singletons."""
    from corpus_kb.server_wiring_duckdb import wire_projections_full

    projections = await wire_projections_full(gateway, app, embedder)
    return {
        "embed_projection": projections.embed_projection,
        "docs_projection": projections.docs_projection,
        "event_reader": projections.event_reader,
    }


async def _init_rag_backend(
    cfg: dict[str, Any], gateway: Any, embedder: Any, services: dict[str, Any]
) -> None:
    """The DuckDB RAG mirror (issue #330 arm), initialized off the boot path."""
    from corpus_kb.storage.duckdb_rag import DuckDbRagBackend

    embedding = cfg.get("embedding", {}) or {}
    dimensions = int(embedding.get("dimensions") or NOMIC_EMBEDDING_DIMENSIONS)
    rag_backend = DuckDbRagBackend(gateway, embedder, dimensions=dimensions)
    await rag_backend.initialize()
    services["rag_backend"] = rag_backend


def start_model_lane(
    cfg: dict[str, Any],
    gateway: Any,
    conn_str: str,
    services: dict[str, Any],
    wired: asyncio.Event,
) -> asyncio.Task[None] | None:
    """Start the one background lane task; None without a running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        wired.set()
        return None
    return loop.create_task(
        wire_model_lane(cfg, gateway, conn_str, services, wired), name=LANE_TASK_NAME
    )


async def stop_lane_wiring(task: asyncio.Task[None] | None) -> bool:
    """Cancel the lane task and the projection runs it started. Safe on None."""
    if task is None:
        return False
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return True


async def stop_lane_or_projections(
    lane_task: asyncio.Task[None] | None,
    projection_task: asyncio.Task[object] | None,
    docs_projection_task: asyncio.Task[object] | None,
) -> None:
    """The one shutdown seam for the background work ``run_all`` started.

    With a model lane, cancel it (the lane cancels its projection runs).
    Without one (Postgres, or a lane that never started), cancel the two
    projection tasks directly, the pre-0c way.
    """
    if await stop_lane_wiring(lane_task):
        return
    for task in (projection_task, docs_projection_task):
        if task is not None:
            task.cancel()
    for task in (projection_task, docs_projection_task):
        if task is None:
            continue
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        except Exception as exc:
            logger.warning("Projection stopped with an error: %s", exc)


async def _gather_cancelled(tasks: list[asyncio.Task[object]]) -> None:
    """Wait out the cancelled projection tasks; their CancelledError is noise."""
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await task
