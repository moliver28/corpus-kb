"""The chunk-signals parity leg (issue #361).

One catalogue op's leg, kept in its own module: ``_parity_legs`` sits at
its size ceiling and merges this dict into ``LEGS`` at definition time.
"""

from __future__ import annotations

from typing import Any

from _parity_legs_specs import _get, _Leg, _mcp, _sock

CHUNK_ID = "00000000-0000-0000-0000-00000000000d"


async def _shared_signals_for_chunk(ctx: dict[str, Any]) -> dict[str, Any]:
    from corpus_kb.tools.chunk_signal_tools import signals_for_chunk

    return await signals_for_chunk(ctx["pool"], CHUNK_ID)


CHUNK_LEGS: dict[str, _Leg] = {
    "signals_for_chunk": _Leg(
        _shared_signals_for_chunk,
        _get(f"/api/chunks/{CHUNK_ID}/signals", {}),
        _sock("signals_for_chunk", {"chunk_id": CHUNK_ID}),
        _mcp({"chunk_id": CHUNK_ID}),
    ),
}
