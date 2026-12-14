"""U21 selectivity probe + exact-scan policy (SYNC-06 split).

Moved out of ``retrieval_settings.py`` (its per-file ceiling blocked the
SYNC-06 key additions; this block is self-contained). Import paths stay
stable: ``retrieval_settings`` re-exports these names. Layering:
handlers and research both import this module.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol, cast

logger = logging.getLogger(__name__)


def selectivity_ratio(matched: int, total: int) -> float:
    """matched/total clamped to [0, 1]; an empty scope is maximally selective."""
    if total <= 0:
        return 0.0
    return min(1.0, max(0.0, matched / total))


class SelectivityReader(Protocol):
    """Minimal asyncpg.Connection surface the selectivity probe needs."""

    async def fetchrow(self, sql: str, *args: object) -> object | None:
        """Run one paired-count query; returns the row or None."""
        ...


async def estimate_selectivity(
    conn: SelectivityReader,
    count_sql: str,
    params: list[object],
) -> float | None:
    """Run one paired-count probe (total + FILTER-matched) and return the ratio.

    ``count_sql`` must select ``total`` and ``matched`` (see the
    ``*_COUNT_SQL`` constants at the call sites). Any probe failure returns
    None and the caller fails OPEN to the ANN path — a broken probe must
    never break search; it only costs the U21 optimization.
    """
    try:
        row = await conn.fetchrow(count_sql, *params)
    except Exception as exc:
        logger.warning("Selectivity probe failed; staying on the ANN path: %s", exc)
        return None
    if row is None:
        return None
    record = cast("Mapping[str, Any]", row)
    try:
        return selectivity_ratio(int(record["matched"]), int(record["total"]))
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("Selectivity probe returned unusable row: %s", exc)
        return None


def should_use_exact_scan(
    has_filters: bool,
    selectivity: float | None,
    threshold: float,
) -> bool:
    """U21 arm-selection policy.

    Exact scan only for FILTERED queries whose estimated selectivity falls
    below the threshold. Unfiltered queries never take the exact path (a
    full-table exact distance scan defeats the index for no correctness
    gain — selectivity 1.0 is above any sane threshold anyway).
    ``selectivity=None`` (probe failed) fails OPEN to the ANN path: the ANN
    answer is approximate, the exact answer is merely slow.
    """
    if not has_filters:
        return False
    if selectivity is None:
        return False
    return selectivity < threshold
