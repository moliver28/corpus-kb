"""Off-loop CPU seam for the ingest pipeline (issue #716).

The unstructured partition step is CPU-bound. Run inline it stalls the
single asyncio loop, so one big ingest freezes every surface on the same
server (HTTP, socket, MCP, projections) until the parse ends. This module
is the ONE seam: ``run_pipeline`` moves strategy resolution + the plan
build through :func:`to_thread`, so the loop keeps serving while the parse
runs in a worker thread. Embedding was already async HTTP; the store stage
awaits the async gateway.

Threading is sound here: the CPU stage reads no database state (the DuckDB
single-writer gate stays untouched), and unstructured's slow paths release
the GIL in native code. Native-crash isolation needs a process, not a
thread — see queue/worker.py for the worker-process story.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...ingestion.registry import StrategyResolution

from ...ingestion.base import DETECT_HEAD_CHARS, SourceProfile
from ...ingestion.registry import resolve_strategy


def to_thread(fn: Any, /, *args: Any) -> Any:
    """Run one sync CPU stage on a worker thread; one indirection for tests.

    Tests patch this name to prove the CPU stage left the event loop and
    to keep that proof timing-free.
    """
    return asyncio.to_thread(fn, *args)


def resolve_and_build(
    text: str,
    path: str,
    source_type: str,
    config: dict[str, Any],
    strategy_name: str | None,
    ingestion_profile: object,
    is_file: bool,
) -> tuple[StrategyResolution, Any]:
    """Sync CPU stage: resolve ONE strategy and build the ChunkPlan.

    Pure CPU + file reads: no storage seam, no loop primitives, so thread
    execution is safe. The return pair lives in the caller's process.
    """
    resolution = resolve_strategy(
        source_type,
        Path(path).name,
        text[:DETECT_HEAD_CHARS],
        config,
        strategy_override=strategy_name,
        profile=ingestion_profile,
    )
    profile = SourceProfile(source_type=source_type, is_file=is_file, path=path, config=config)
    plan = resolution.strategy.build_chunks(text, Path(path).name, profile)
    return resolution, plan
