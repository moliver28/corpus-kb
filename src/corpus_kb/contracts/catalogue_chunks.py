"""The operation catalogue: the chunks family (issue #361).

Chunk-scoped reads over stored materialized data. ``signals_for_chunk``
is the first row: it exposes the ``chunk_signals`` records the write side
already persists, so a surface can render what is recorded about a chunk.
Registry-first: row first, then surfaces, then gates.
"""

from __future__ import annotations

from corpus_kb.contracts.model import (
    CLI,
    DEFAULT_TENANT_ID,
    HTTP,
    MCP,
    SOCKET,
    Operation,
    ParamSpec,
    SurfaceSpec,
)

_TENANT = ParamSpec("tenant_id", default=DEFAULT_TENANT_ID)

CHUNKS_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="signals_for_chunk",
        family="chunks",
        description="List one chunk's stored signals. Rows carry code, signal, score, detail.",
        handler="corpus_kb.tools.chunk_signal_tools:signals_for_chunk",
        params=(
            ParamSpec("chunk_id", required=True),
            ParamSpec("code_id"),
            ParamSpec("limit", default=100),
            ParamSpec("offset", default=0),
            _TENANT,
        ),
        envelope_keys=("status", "result"),
        surfaces=(
            SurfaceSpec(MCP, "signals_for_chunk"),
            SurfaceSpec(CLI, "coding signals-for-chunk"),
            SurfaceSpec(HTTP, "/api/chunks/{chunk_id}/signals", "GET"),
            SurfaceSpec(SOCKET, "signals_for_chunk"),
        ),
        exit_codes=(0, 1, 3),
    ),
)
