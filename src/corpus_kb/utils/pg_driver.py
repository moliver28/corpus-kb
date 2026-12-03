"""Helpers for the optional Postgres drivers (perf program W1-b).

The Postgres stack (asyncpg, psycopg) ships in the separate
``[postgres]`` extra, so dual-backend code paths must run without it.
This module answers three needs:

* Type checks against driver classes (``is_pg_pool``, the
  ``*_error_types`` helpers) never import the driver. They read
  ``sys.modules`` only: a driver absent from ``sys.modules`` cannot
  have produced the object under check, so the empty or False answer
  is exact, not a guess.
* ``require_asyncpg`` / ``require_psycopg`` import a driver for a
  Postgres-only entry point, or raise an ``ImportError`` whose
  remediation names the ``[postgres]`` extra install line for both
  layouts (clone and installed package).
* Every helper is cheap enough to sit inside a hot except clause or
  a per-call branch.

Import this module freely from any layer: its own module-level
imports are stdlib-only, so a base install stays driver-free.
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import TYPE_CHECKING, TypeGuard, cast

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "is_pg_pool",
    "pg_error_types",
    "pg_undefined_function_types",
    "pg_undefined_table_types",
    "psycopg_error_types",
    "psycopg_not_supported_types",
    "require_asyncpg",
    "require_psycopg",
]


def _driver_types(module_name: str, attr: str) -> tuple[type[Exception], ...]:
    """(class,) when the named driver module is loaded, else ().

    ``sys.modules.get`` never imports. A driver that was never imported
    cannot have raised the exception under check, so ``()`` is the exact
    answer and the ``except`` clause simply never matches.
    """
    module = sys.modules.get(module_name)
    if module is None:
        return ()
    kind = getattr(module, attr, None)
    if isinstance(kind, type) and issubclass(kind, Exception):
        return (kind,)
    return ()


def pg_error_types() -> tuple[type[Exception], ...]:
    """The asyncpg error base class to catch, or () without the extra."""
    return _driver_types("asyncpg", "PostgresError")


def pg_undefined_table_types() -> tuple[type[Exception], ...]:
    """The asyncpg class for a missing table, or () without the extra."""
    return _driver_types("asyncpg", "UndefinedTableError")


def pg_undefined_function_types() -> tuple[type[Exception], ...]:
    """The asyncpg class for a missing SQL function, or () without it."""
    return _driver_types("asyncpg", "UndefinedFunctionError")


def psycopg_error_types() -> tuple[type[Exception], ...]:
    """The psycopg error base class to catch, or () without the extra."""
    return _driver_types("psycopg", "Error")


def psycopg_not_supported_types() -> tuple[type[Exception], ...]:
    """The psycopg class for a libpq feature gap, or () without the extra."""
    return _driver_types("psycopg", "NotSupportedError")


def is_pg_pool(obj: object) -> TypeGuard[asyncpg.Pool]:
    """True only when asyncpg is loaded and ``obj`` is an ``asyncpg.Pool``.

    Any live pool was created by asyncpg, so the driver is always in
    ``sys.modules`` at check time; the False answer without the extra
    is exact. The TypeGuard answer narrows the store unions the same
    way the direct ``isinstance`` check did before this helper.
    """
    module = sys.modules.get("asyncpg")
    pool_type = getattr(module, "Pool", None) if module is not None else None
    if not isinstance(pool_type, type):
        return False
    return isinstance(obj, pool_type)


#: The remediation ``require_*`` raises with. It names both install
#: forms (clone and installed package) instead of detecting the layout
#: here: the layout detector lives behind ``install_layout``, whose
#: asset resolver imports the ``_setup`` package, and a driver helper
#: every layer imports must stay free of that edge on any
#: import-linter version.
_BOTH_FORMS = (
    'pip install -e ".[postgres]" in a clone, or '
    'pip install "corpus-kb[postgres]" for an installed package'
)


def require_asyncpg() -> ModuleType:
    """Import asyncpg for a Postgres-only entry point, or raise honestly.

    The ``ImportError`` carries the exact install line, so the failure
    is an instruction, not a stack trace.
    """
    try:
        import asyncpg
    except ImportError as exc:
        message = "The Postgres driver (asyncpg) is missing. Install it: "
        raise ImportError(f"{message}{_BOTH_FORMS}.") from exc
    return cast(ModuleType, asyncpg)


def require_psycopg() -> ModuleType:
    """Import psycopg for a Postgres-only entry point, or raise honestly.

    Same contract as :func:`require_asyncpg`, for the psycopg driver
    the eventsourcing Postgres store and the migrate-data legs use.
    """
    try:
        import psycopg
    except ImportError as exc:
        message = "The Postgres driver (psycopg) is missing. Install it: "
        raise ImportError(f"{message}{_BOTH_FORMS}.") from exc
    return cast(ModuleType, psycopg)
