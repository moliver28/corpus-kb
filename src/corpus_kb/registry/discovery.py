"""The ONE discovery seam over the register kinds (seam R1).

Three kinds answer here: ``surfaces`` (the research/coding command
rows), ``capabilities`` (the machine-capability table rows), and
``methods`` (the analysis method register, indexed read-only; the
domain module stays in ``analysis``).

``kinds`` lists the kinds. ``get`` answers one row by id (``name`` for
surfaces, ``id`` otherwise). ``query`` answers rows in stable order,
optionally filtered by one case-insensitive substring.

Import of this module is stdlib-only and free of side effects. Each
kind's source module loads on first use (Law 1): importing costs
nothing, and no probe or register check runs here.
"""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from corpus_kb.analysis.method_register import MethodRecord
    from corpus_kb.registry.capabilities.base import Row
    from corpus_kb.registry.surfaces import Surface

#: The register kinds, in stable order.
KINDS: tuple[str, ...] = ("surfaces", "capabilities", "methods")

#: The text fields each kind's substring filter reads.
_TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "surfaces": ("name", "cli_path", "mcp_tool", "description"),
    "capabilities": ("id", "kind", "reuse", "trigger", "hint"),
    "methods": ("id", "name", "summary"),
}


def _check(kind: str) -> None:
    """Reject an unknown kind with the valid set in the message."""
    if kind not in KINDS:
        raise ValueError(f"unknown register kind: {kind}. Use one of: {', '.join(KINDS)}")


@cache
def _surfaces() -> tuple[Surface, ...]:
    """The surface rows, loaded on first use."""
    from corpus_kb.registry.surfaces import SURFACES

    return tuple(SURFACES)


@cache
def _capabilities() -> tuple[Row, ...]:
    """The capability rows, loaded on first use (no probe runs)."""
    from corpus_kb.registry.capabilities import all_rows

    return tuple(all_rows())


@cache
def _methods() -> tuple[MethodRecord, ...]:
    """The method rows, loaded on first use (read-only index)."""
    from corpus_kb.analysis.method_register_loader import load_method_register

    return tuple(load_method_register().methods)


def kinds() -> tuple[str, ...]:
    """The register kinds, in stable order."""
    return KINDS


def get(kind: str, row_id: str) -> Surface | Row | MethodRecord | None:
    """One row by kind and id, or None when no row matches."""
    _check(kind)
    if kind == "surfaces":
        return next((s for s in _surfaces() if s.name == row_id), None)
    if kind == "capabilities":
        return next((r for r in _capabilities() if r.id == row_id), None)
    return next((m for m in _methods() if m.id == row_id), None)


def query(kind: str, text_contains: str | None = None) -> tuple[Surface | Row | MethodRecord, ...]:
    """The kind's rows in stable order; with ``text_contains``, the hits.

    The filter matches one case-insensitive substring over the row's
    text fields (see ``_TEXT_FIELDS``).
    """
    _check(kind)
    if kind == "surfaces":
        rows: tuple[Surface | Row | MethodRecord, ...] = _surfaces()
    elif kind == "capabilities":
        rows = _capabilities()
    else:
        rows = _methods()
    if text_contains is None:
        return rows
    needle = text_contains.lower()
    fields = _TEXT_FIELDS[kind]
    return tuple(
        row
        for row in rows
        if any(needle in str(getattr(row, name, "") or "").lower() for name in fields)
    )


__all__ = ["KINDS", "get", "kinds", "query"]
