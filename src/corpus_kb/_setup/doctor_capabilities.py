"""The doctor's capability section (moving-parts F1).

One seam between the capability table and the two doctor surfaces: the
text printer for the reused / lazy / missing lists, and the fetch that
turns one config into those lists. The machine ``--json`` report never
gains a capability key here — the machine block belongs to the
degraded-design program (cross-program K2/F-4). The lists are
informational; the exit code never reads them.
"""

from __future__ import annotations

from typing import Any, cast

from corpus_kb.registry.capabilities import CapabilityLists, ProbeContext, classify


async def capability_lists(
    config: dict[str, Any], conn_str: str, ollama_ok: bool
) -> CapabilityLists:
    """The three lists for one deployment (computes-once per process)."""
    context = ProbeContext(
        config=cast("dict[str, object]", config), conn_str=conn_str, ollama_ok=ollama_ok
    )
    return await classify(context)


def print_capability_lists(lists: CapabilityLists) -> None:
    """The capability section: three lists, lines added and none lost.

    Reused rows are present. Lazy rows arrive on first use or on one
    command. Missing rows block a configured feature, so each names
    its fix.
    """
    print("\nCapabilities:")
    reused = ", ".join(row.id for row in lists.reused) or "none"
    lazy = ", ".join(row.id for row in lists.lazy) or "none"
    print(f"  Reused: {reused}")
    print(f"  Lazy (will download on first use): {lazy}")
    if lists.missing:
        print("  Missing (blocks a feature):")
        for row in lists.missing:
            hint = f" - {row.hint}" if row.hint else ""
            print(f"    {row.id}{hint}")
    else:
        print("  Missing (blocks a feature): none")


__all__ = ["capability_lists", "print_capability_lists"]
