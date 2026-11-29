"""``get_type_hints`` that survives lazily imported dependencies.

Surfaces introspect shared handlers whose ``pool`` parameters name
asyncpg — a ``TYPE_CHECKING`` import since the Postgres stack moved to
the ``[postgres]`` extra (perf program W1-b). With the extra installed
the lazy import resolves and the hints are IDENTICAL to the pre-sweep
ones; without it the introspection degrades to an empty mapping and the
handlers' own validation covers the request — never a 500.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from collections.abc import Callable
from typing import Any


def safe_type_hints(fn: Callable[..., Any]) -> dict[str, Any]:
    """Resolve ``fn``'s type hints, tolerating unavailable lazy imports.

    The happy path is a plain ``get_type_hints(fn)`` (zero overhead when
    every named import resolves). On ``NameError`` — a module whose
    annotations reference a dependency this install lacks — the resolver
    retries with ``asyncpg`` injected into the function's module
    globals when the extra IS installed, else returns ``{}``.
    """
    from typing import get_type_hints

    try:
        return get_type_hints(fn)
    except NameError:
        pass
    module = sys.modules.get(fn.__module__)
    globalns = dict(vars(module)) if module is not None else {}
    if globalns.get("asyncpg") is None and importlib.util.find_spec("asyncpg") is not None:
        globalns["asyncpg"] = importlib.import_module("asyncpg")
    try:
        return get_type_hints(fn, globalns=globalns)
    except NameError:
        return {}


__all__ = ["safe_type_hints"]
