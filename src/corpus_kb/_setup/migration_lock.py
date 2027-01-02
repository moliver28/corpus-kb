"""Postgres advisory lock that serializes schema migrations and base bootstrap.

Two migrators racing a fresh database used to hit raw unique violations on
``pg_namespace_nspname_index`` / ``pg_type_typname_nsp_index``. Every
migration entry point takes this session-level lock before reading or
creating ``corpus.schema_migrations``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

MIGRATION_LOCK_KEY = "corpus_kb.schema_migrations"
# A separate transaction-scoped key for creating the tracking table: a
# privileged migration run holds the session lock on one connection and
# creates the table from a second connection, so the keys must not collide.
TABLE_LOCK_KEY = "corpus_kb.schema_migrations.table"

_LOCK_SQL = "SELECT pg_advisory_lock(hashtextextended($1, 0))"
_UNLOCK_SQL = "SELECT pg_advisory_unlock(hashtextextended($1, 0))"
_XACT_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))"


class _ExecConn(Protocol):
    """The one connection method these helpers use."""

    async def execute(self, query: str, *args: object) -> object: ...


@asynccontextmanager
async def migration_lock(conn: _ExecConn) -> AsyncIterator[None]:
    """Hold the migration advisory lock for the duration of the block."""
    await conn.execute(_LOCK_SQL, MIGRATION_LOCK_KEY)
    try:
        yield
    finally:
        await conn.execute(_UNLOCK_SQL, MIGRATION_LOCK_KEY)


async def lock_migrations_transaction(conn: _ExecConn) -> None:
    """Take the tracking-table lock inside the caller's open transaction."""
    await conn.execute(_XACT_LOCK_SQL, TABLE_LOCK_KEY)
