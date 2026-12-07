"""The F1 capability rows: one assembler over the grouped row modules.

The groups (design section 5): services and native libs
(``rows_services``), storage and weight sets (``rows_storage``), and
the optional pip extras (``rows_extras``). The registry's model-family
rows join the table in ``table`` — this module holds only the F1 rows.
"""

from __future__ import annotations

from corpus_kb.registry.capabilities.base import Row
from corpus_kb.registry.capabilities.rows_extras import EXTRA_MARKERS
from corpus_kb.registry.capabilities.rows_extras import build_rows as build_extras
from corpus_kb.registry.capabilities.rows_services import build_rows as build_services
from corpus_kb.registry.capabilities.rows_storage import build_rows as build_storage

_ROWS: tuple[Row, ...] | None = None


def capability_rows() -> tuple[Row, ...]:
    """The F1 rows, built once, in the pinned group order."""
    global _ROWS
    if _ROWS is None:
        _ROWS = (*build_services(), *build_storage(), *build_extras())
    return _ROWS


def reset_rows_cache() -> None:
    """Test seam: drop the built row tuple."""
    global _ROWS
    _ROWS = None


__all__ = ["EXTRA_MARKERS", "capability_rows", "reset_rows_cache"]
