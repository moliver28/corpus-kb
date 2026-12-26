"""Postgres migration 056: composite embedding-cache key safety (issue #548).

Runs the real 056 file and its rollback against an isolated schema on the
live test database. Covers the rebuild from the legacy sha256-only key,
the idempotent rerun, the fail-loud NULL/empty-model guard, and the
rollback's duplicate guard.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import asyncpg

pytestmark = [pytest.mark.requires_postgres]

_MIGRATIONS = Path(__file__).resolve().parent.parent / "src/corpus_kb/migrations"
_FORWARD = _MIGRATIONS / "056_embedding_cache_composite_pk.sql"
_ROLLBACK = _MIGRATIONS / "rollback_056_embedding_cache_composite_pk.sql"
_DIM = 2560
_HALF_VEC = "[" + ",".join(["0.25"] * _DIM) + "]"


async def _make_schema(
    conn: asyncpg.Connection, schema: str, *, nullable_model: bool = False
) -> None:
    model_sql = "model TEXT" if nullable_model else "model TEXT NOT NULL"
    await conn.execute(f"CREATE SCHEMA {schema}")
    await conn.execute(f"SET search_path TO {schema}, public")
    await conn.execute(
        "CREATE TABLE embedding_cache_2560 ("
        "sha256 VARCHAR(64) PRIMARY KEY, "
        f"{model_sql}, "
        "vector halfvec(2560) NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
    )


async def _drop_schema(conn: asyncpg.Connection, schema: str) -> None:
    await conn.execute("RESET search_path")
    await conn.execute(f"DROP SCHEMA {schema} CASCADE")


async def _seed(conn: asyncpg.Connection, key: str, model: str | None) -> None:
    await conn.execute(
        "INSERT INTO embedding_cache_2560 (sha256, model, vector) VALUES ($1, $2, $3::halfvec)",
        key,
        model,
        _HALF_VEC,
    )


async def _pk_columns(conn: asyncpg.Connection) -> list[str]:
    rows = await conn.fetch(
        "SELECT a.attname FROM pg_constraint c"
        " JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true"
        " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum"
        " WHERE c.conrelid = 'embedding_cache_2560'::regclass AND c.contype = 'p'"
        " ORDER BY k.ord"
    )
    return [str(row["attname"]) for row in rows]


async def _apply(conn: asyncpg.Connection, sql: str) -> None:
    async with conn.transaction():
        await conn.execute(sql)


@pytest.mark.asyncio
async def test_056_upgrades_legacy_rows_and_reruns_cleanly(pg_pool: asyncpg.Pool) -> None:
    """The legacy sha256-only key rebuilds to (sha256, model) without loss."""
    schema = "mig056_legacy"
    async with pg_pool.acquire() as conn:
        await _make_schema(conn, schema)
        try:
            await _seed(conn, "a" * 64, "model-a")
            await _seed(conn, "b" * 64, "model-a")
            await _apply(conn, _FORWARD.read_text(encoding="utf-8"))
            assert await _pk_columns(conn) == ["sha256", "model"]
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 2

            # The same sha256 now coexists under a second model.
            await _seed(conn, "a" * 64, "model-b")
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 3

            # A direct rerun is a no-op rebuild that keeps every row.
            await _apply(conn, _FORWARD.read_text(encoding="utf-8"))
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 3
        finally:
            await _drop_schema(conn, schema)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_model", [None, "", "   "])
async def test_056_fails_loud_and_reruns_after_bad_model_fix(
    pg_pool: asyncpg.Pool, bad_model: str | None
) -> None:
    """A NULL or blank legacy model aborts the rebuild and keeps rows intact."""
    import asyncpg

    schema = "mig056_bad_model"
    async with pg_pool.acquire() as conn:
        await _make_schema(conn, schema, nullable_model=True)
        try:
            await _seed(conn, "c" * 64, bad_model)
            with pytest.raises(asyncpg.PostgresError, match="NULL or empty model"):
                await _apply(conn, _FORWARD.read_text(encoding="utf-8"))
            # The transaction rolled back: old key and row both survive.
            assert await _pk_columns(conn) == ["sha256"]
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 1

            await conn.execute("UPDATE embedding_cache_2560 SET model = 'model-fixed'")
            await _apply(conn, _FORWARD.read_text(encoding="utf-8"))
            assert await _pk_columns(conn) == ["sha256", "model"]
            assert (await conn.fetchval("SELECT model FROM embedding_cache_2560")) == "model-fixed"
        finally:
            await _drop_schema(conn, schema)


@pytest.mark.asyncio
async def test_rollback_056_restores_single_key_or_fails_loud(
    pg_pool: asyncpg.Pool,
) -> None:
    """Rollback keeps both rows safe: duplicate sha256 aborts, unique restores."""
    import asyncpg

    schema = "mig056_rollback"
    async with pg_pool.acquire() as conn:
        await _make_schema(conn, schema)
        try:
            await _seed(conn, "d" * 64, "model-a")
            await _apply(conn, _FORWARD.read_text(encoding="utf-8"))
            await _seed(conn, "d" * 64, "model-b")

            with pytest.raises(asyncpg.PostgresError, match="more than one model"):
                await _apply(conn, _ROLLBACK.read_text(encoding="utf-8"))
            assert await _pk_columns(conn) == ["sha256", "model"]
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 2

            await conn.execute("DELETE FROM embedding_cache_2560 WHERE model = 'model-b'")
            await _apply(conn, _ROLLBACK.read_text(encoding="utf-8"))
            assert await _pk_columns(conn) == ["sha256"]
            assert await conn.fetchval("SELECT count(*) FROM embedding_cache_2560") == 1
        finally:
            await _drop_schema(conn, schema)
