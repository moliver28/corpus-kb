"""``safe_type_hints`` keeps the real hints when the driver is absent.

The HTTP surface's int/bool coercion and the MCP schemas ride these
hints. A handler annotation naming asyncpg (a ``TYPE_CHECKING`` import
since the ``[postgres]`` extra) must not blank the whole mapping — the
W1-b P0 degraded every hint to str without the extra.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from corpus_kb.utils import type_hints
from corpus_kb.utils.type_hints import safe_type_hints

if TYPE_CHECKING:
    import asyncpg

_PRIMITIVES = ("limit", "tags", "flag", "return")


def _probe(
    pool: asyncpg.Pool | None, limit: int = 5, tags: list[str] | None = None, flag: bool = False
) -> dict[str, int]:
    return {}


def test_real_hints_survive_with_asyncpg_blocked(monkeypatch: Any) -> None:
    """The stub namespace resolves every non-driver hint exactly."""
    monkeypatch.setattr(type_hints, "_find_spec", lambda name: None)
    hints = safe_type_hints(_probe)
    assert set(hints) == {"pool", "limit", "tags", "flag", "return"}
    assert hints["limit"] is int
    assert hints["flag"] is bool
    assert hints["tags"] == list[str] | None
    assert hints["return"] == dict[str, int]


def test_real_hints_survive_the_none_sentinel(monkeypatch: Any) -> None:
    """The sys.modules None sentinel (find_spec raises) also resolves."""
    monkeypatch.setitem(sys.modules, "asyncpg", None)
    hints = safe_type_hints(_probe)
    assert hints["limit"] is int
    assert hints["flag"] is bool
    assert hints["tags"] == list[str] | None


def test_the_driver_stub_answers_any() -> None:
    """The stub's attribute reads answer Any, so unions stay resolvable."""
    stub = type_hints._DriverStub()
    assert stub.Pool is Any
    assert stub.Anything is Any


def test_hints_resolve_with_the_extra_installed() -> None:
    """With asyncpg importable the mapping resolves the same primitives."""
    hints = safe_type_hints(_probe)
    assert hints["limit"] is int
    assert hints["flag"] is bool
    assert hints["tags"] == list[str] | None
    assert hints["return"] == dict[str, int]
