"""``get_type_hints`` that survives lazily imported dependencies.

Surfaces introspect shared handlers whose ``pool`` parameters name
asyncpg — a ``TYPE_CHECKING`` import since the Postgres stack moved to
the ``[postgres]`` extra (perf program W1-b). With the extra installed
the lazy import resolves and the hints are IDENTICAL to the pre-sweep
ones; without it a tiny asyncpg stand-in still lets every real hint
(int, bool, list[str], ...) resolve, so HTTP coercion and MCP schemas
keep their types and never degrade to str.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from typing import Any


class _DriverStub:
    """Attribute proxy standing in for an absent optional driver.

    Every attribute read answers ``Any``, so annotation expressions such
    as ``asyncpg.Pool | None`` or ``dict[str, asyncpg.Record]`` evaluate
    during hint resolution and the real hints around them stay intact.
    """

    def __getattr__(self, name: str) -> Any:
        return Any


def _find_spec(name: str) -> ModuleSpec | None:
    """Spec lookup seam (tests block the driver through this)."""
    try:
        return importlib.util.find_spec(name)
    except ValueError:
        # A None sys.modules entry (the test sentinel) marks the module
        # absent, and find_spec raises on it instead of answering None.
        return None


def _stub_namespace(globalns: dict[str, Any], name: str) -> dict[str, Any]:
    """Bind ``name`` to the real driver when present, else the stub."""
    if globalns.get(name) is not None:
        return globalns
    if _find_spec(name) is not None:
        globalns[name] = importlib.import_module(name)
    else:
        globalns[name] = _DriverStub()
    return globalns


def safe_type_hints(fn: Callable[..., Any]) -> dict[str, Any]:
    """Resolve ``fn``'s type hints, tolerating unavailable lazy imports.

    The happy path is a plain ``get_type_hints(fn)`` (zero overhead when
    every named import resolves). On ``NameError`` — a module whose
    annotations reference a dependency this install lacks — the resolver
    retries with the driver injected into the function's module globals:
    the real module when the extra is installed, a stub namespace when
    it is not. Only a hint that names no known dependency returns ``{}``.
    """
    from typing import get_type_hints

    try:
        return get_type_hints(fn)
    except NameError:
        pass
    module = sys.modules.get(fn.__module__)
    globalns = dict(vars(module)) if module is not None else {}
    globalns = _stub_namespace(globalns, "asyncpg")
    globalns = _stub_namespace(globalns, "psycopg")
    try:
        return get_type_hints(fn, globalns=globalns)
    except NameError:
        return {}


__all__ = ["safe_type_hints"]
