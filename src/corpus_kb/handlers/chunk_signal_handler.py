"""Chunk-signal read handler (issue #361): stored ``chunk_signals`` rows.

The ``chunk_signals`` table (migrations 012/015) already stores analysis
and pooling output per chunk. This handler is its ONE read seam: the tool
layer, the GET route, the socket arm, the MCP tool, and the CLI command
all answer through it. It takes an asyncpg pool or a SqlGateway, like
``TagHandler``, so DuckDB serves the read the same way Postgres does.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.errors import ValidationError
from corpus_kb.storage.gateway import Row, SqlGateway
from corpus_kb.storage.tenant_conn import tenant_connection

__all__ = ["MAX_LIMIT", "ChunkSignalHandler"]

MAX_LIMIT = 500


def _window(limit: int, offset: int) -> tuple[int, int]:
    """Validate the page window; the cap clamps, junk is a typed error."""
    for name, value in (("limit", limit), ("offset", offset)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"{name} must be an integer")
        if value < 0:
            raise ValidationError(f"{name} must be zero or greater")
    if limit == 0:
        raise ValidationError("limit must be at least 1")
    return min(limit, MAX_LIMIT), offset


def _row(row: Row) -> dict[str, object]:
    """One signal row as JSON-safe values (both engines agree)."""
    data = dict(row)
    chunk_id = data.get("chunk_id")
    score = data.get("score")
    created = data.get("created_at")
    return {
        "chunk_id": str(chunk_id) if chunk_id is not None else None,
        "code_id": str(data.get("code_id") or ""),
        "signal": str(data.get("signal") or ""),
        "score": float(score) if isinstance(score, Decimal | float | int) else None,
        "detail": str(data.get("detail") or ""),
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
    }


class ChunkSignalHandler:
    """Reads the stored per-chunk signals."""

    def __init__(self, store: asyncpg.Pool | SqlGateway) -> None:
        self._store = store

    async def handle_signals_for_chunk(
        self,
        tenant_id: UUID,
        chunk_id: UUID,
        code_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, object]]:
        """List one chunk's stored signals, bounded and deterministically ordered.

        The natural key is (chunk_id, code_id, signal, tenant_id) after
        migrations/015, so ``ORDER BY code_id, signal`` is a total order
        for one chunk and tenant. ``code_id`` narrows the read to one code.
        """
        page, start = _window(limit, offset)
        args: list[object] = [str(chunk_id), str(tenant_id)]
        where = "chunk_id=$1 AND tenant_id=$2"
        if code_id is not None:
            args.append(code_id)
            where += f" AND code_id=${len(args)}"
        args.extend((page, start))
        sql = (
            "SELECT chunk_id, code_id, signal, score, detail, created_at"
            f" FROM chunk_signals WHERE {where}"
            f" ORDER BY code_id, signal LIMIT ${len(args) - 1} OFFSET ${len(args)}"
        )
        async with tenant_connection(self._store, tenant_id, readonly=True) as conn:
            rows = await conn.fetch(sql, *args)
        return [_row(row) for row in rows]
