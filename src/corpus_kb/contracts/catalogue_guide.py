"""The operation catalogue: the guide family (novice op-discovery).

One row: ``guide``, the catalogue front door. A goal written in plain
words goes in; the ranked operations that fit the goal come out, each
with the phrases that matched and a score. The matcher is
:mod:`corpus_kb.registry.op_finder` — pure and deterministic: no
database, no embedder, no config. The row declares all four surfaces,
so every harness (MCP, CLI, HTTP, socket) can answer "which operation
do I use?" the same way.

Registry-first rule: change the row first, then the surfaces, then the
gates. All strings are plain English (ASD-STE100).
"""

from __future__ import annotations

from corpus_kb.contracts.model import (
    CLI,
    HTTP,
    MCP,
    SOCKET,
    Operation,
    ParamSpec,
    SurfaceSpec,
)

GUIDE_ENVELOPE = ("status", "goal", "matches", "next_step")

GUIDE_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="guide",
        family="guide",
        description="Find the operation that fits a goal written in plain words.",
        handler="corpus_kb.tools.guide_tools:guide",
        params=(
            ParamSpec("goal", required=True),
            ParamSpec("k", default=3),
        ),
        envelope_keys=GUIDE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "guide"),
            SurfaceSpec(CLI, "guide"),
            SurfaceSpec(HTTP, "/api/guide", "POST"),
            SurfaceSpec(SOCKET, "guide"),
        ),
        exit_codes=(0, 1, 3),
    ),
)

__all__ = ["GUIDE_ENVELOPE", "GUIDE_OPERATIONS"]
