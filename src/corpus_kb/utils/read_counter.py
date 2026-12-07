"""The process-global read counter (F3a; the F0 IDLE leg reads it).

The DuckDB gateway counts one read per ``fetch`` call — ``fetch`` is the
one read choke point on that gateway (``fetchrow`` and ``fetchval``
delegate to it). The reserved ``server_info`` method reports the count.

Postgres pool reads are not counted yet; the shipped default engine is
DuckDB, and the F0 footprint leg widens the counter when it needs the
Postgres number. Writes are never counted.
"""

from __future__ import annotations

_COUNT = 0


def count_read() -> None:
    """One SQL read ran on the gateway."""
    global _COUNT
    _COUNT += 1


def read_count() -> int:
    """The reads this process made through the counted gateway seam."""
    return _COUNT


def reset_read_count() -> None:
    """Reset the counter (testing)."""
    global _COUNT
    _COUNT = 0


__all__ = ["count_read", "read_count", "reset_read_count"]
