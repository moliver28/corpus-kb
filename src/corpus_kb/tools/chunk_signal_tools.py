"""Chunk-signal read tool (issue #361): the ONE function every surface calls.

``signals_for_chunk`` answers the stored ``chunk_signals`` rows for one
chunk. The GET route, the socket arm, the MCP tool, and the CLI command
all route through it, so every surface returns the same envelope:
``{"status": "success", "result": [...]}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.storage.gateway import SqlGateway
from corpus_kb.tools._uuid_input import uuid_arg
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID, load_config_or_pass

__all__ = ["signals_for_chunk"]


async def signals_for_chunk(
    pg_pool: asyncpg.Pool | SqlGateway,
    chunk_id: str,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    code_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, object]:
    """List one chunk's stored signals, bounded by the window.

    Delegates to ``ChunkSignalHandler.handle_signals_for_chunk`` -- the
    same call GET /api/chunks/{chunk_id}/signals and the socket
    ``signals_for_chunk`` method make. Rows are ordered
    ``(code_id, signal)``. Envelope: ``{"status", "result"}``.
    """
    from corpus_kb.handlers.chunk_signal_handler import ChunkSignalHandler

    load_config_or_pass(config)
    handler = ChunkSignalHandler(pg_pool)
    rows = await handler.handle_signals_for_chunk(
        uuid_arg(tenant_id, "tenant_id"),
        uuid_arg(chunk_id, "chunk_id"),
        code_id=code_id,
        limit=limit,
        offset=offset,
    )
    return {"status": "success", "result": rows}
