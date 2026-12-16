"""MCP/HTTP/socket/CLI handler for the ``guide`` op (novice op-discovery).

:func:`guide` — the ONE op-layer composition over
:func:`corpus_kb.registry.op_finder.find_operations`. It validates the
goal and the match cap, ranks the catalogue, and builds the shared
envelope ``{status, goal, matches, next_step}``. Each match row carries
the op name, the CLI route (or None), the phrases that matched as
typed, and the score rounded to four places.

``pg_pool`` is accepted for the house handler signature; the guide op
reads no database. ``config`` is accepted the same way and read by no
path today.

Deterministic: same goal, same catalogue — same bytes. The ranks tie
break by op name, so harnesses can snapshot the envelope.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.contracts.model import CLI
from corpus_kb.errors import ValidationError
from corpus_kb.registry.op_finder import MAX_K, NEXT_STEP, find_operations, guide_status

from .ingest_common import DEFAULT_TENANT_ID

if TYPE_CHECKING:
    import asyncpg

__all__ = ["guide"]


def _check_goal(goal: object) -> None:
    """Typed goal check (validation family: 400 / -32602 / exit 1)."""
    if not isinstance(goal, str):
        raise ValidationError(
            "goal: expected text.",
            remediation="Pass the goal as a string.",
        )


def _check_k(k: object) -> None:
    """Typed match-cap check; ``True`` is a bool, not a cap."""
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_K:
        raise ValidationError(
            f"k: {k!r} is out of range. Use a whole number from 1 to {MAX_K}.",
            remediation=f"Pass a whole number from 1 to {MAX_K}.",
        )


async def guide(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    goal: str,
    k: int = 3,
) -> dict[str, object]:
    """Find the catalogue operations that fit one goal, best first.

    Returns ``{status, goal, matches, next_step}``. Status is
    ``resolved``, ``ambiguous``, or ``insufficient``; ``next_step``
    says what the caller does next, one plain sentence per status.
    ``k`` caps the match list (1 to 10; the default is 3).

    Deterministic: no database, no embedder, no config. Same goal and
    same catalogue answer with the same bytes.
    """
    del pg_pool, config, tenant_id  # house signature; the finder is pure
    _check_goal(goal)
    _check_k(k)
    matches = find_operations(goal, k)
    status = guide_status(matches)
    rows: list[dict[str, object]] = [
        {
            "name": match.op.name,
            "cli": next(
                (surface.route for surface in match.op.surfaces if surface.kind == CLI),
                None,
            ),
            "why": list(match.why),
            "score": round(match.score, 4),
        }
        for match in matches
    ]
    return {"status": status, "goal": goal, "matches": rows, "next_step": NEXT_STEP[status]}
