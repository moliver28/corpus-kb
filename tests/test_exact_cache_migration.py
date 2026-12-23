"""Migration 020 behavioral test: research_exact_cache immutability + RLS.

The offline suite (tests/test_exact_cache.py) proves the key derivation and
the GET/PUT SQL against fake connections; THIS file proves the SQL behaves
on a live server. Mirrors the scratch-DB harness pattern (tests/research_db.py):
a throwaway database created via the superuser postgres:postgres account,
migration 020 applied, behavior asserted, database dropped after — and a
clean skip when no Postgres is reachable.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import asyncpg

import research_db

from tests.research_db import RLS_PROBE_ROLE, ensure_rls_probe, super_dsn_for

REPO = Path(__file__).resolve().parent.parent
MIGRATIONS = REPO / "src" / "corpus_kb" / "migrations"
MIGRATION_020 = MIGRATIONS / "020_exact_result_cache.sql"
ROLLBACK_020 = MIGRATIONS / "rollback_020_exact_result_cache.sql"

# Env-derived DSNs (program rule 20): locally the superuser/app roles differ
# from the CI service image defaults.
BASE_DSN = research_db.BASE_DSN
# Per-process name: two live sessions sharing one fixed name force-drop
# each other's database mid-run (issue #327, the research_db.py precedent).
DB_NAME = f"corpus_kb_m020_{os.getpid() % 100000}_test"
DSN = f"{BASE_DSN}/{DB_NAME}"
SUPER_DSN = super_dsn_for("postgres")

TENANT_A = "00000000-0000-0000-0000-00000000000a"
TENANT_B = "00000000-0000-0000-0000-00000000000b"
CACHE_KEY = "a" * 64  # CHAR(64) primary key

pytestmark = pytest.mark.requires_postgres

_INSERT_SQL = """
INSERT INTO research_exact_cache
    (cache_key, tenant_id, component_hashes, response, model_name, model_digest)
VALUES ($1, $2, $3::jsonb, $4::jsonb, $5, $6)
"""


async def _create_db() -> str:
    import asyncpg

    admin = await asyncpg.connect(SUPER_DSN)
    try:
        admin_statements = {
            "drop": f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)',
            "create": f'CREATE DATABASE "{DB_NAME}" OWNER {research_db._PG_USER}',
        }
        await admin.execute(admin_statements["drop"])
        await admin.execute(admin_statements["create"])
    finally:
        await admin.close()

    conn = await asyncpg.connect(DSN)
    try:
        # corpus schema is migration 001's job in the full harness; 020 only
        # needs it to host the trigger function.
        await conn.execute("CREATE SCHEMA IF NOT EXISTS corpus")
        await conn.execute(MIGRATION_020.read_text(encoding="utf-8"))
        # The cross-tenant negative read must run through a NON-superuser
        # role: a superuser bypasses row level security entirely, so the
        # app-role connection would lie about the FORCE RLS contract (the
        # research_db RLS_PROBE_ROLE pattern).
        su = await asyncpg.connect(SUPER_DSN)
        try:
            await ensure_rls_probe(su)
        finally:
            await su.close()
        await conn.execute(f"GRANT SELECT ON research_exact_cache TO {RLS_PROBE_ROLE}")
    finally:
        await conn.close()
    return DSN


async def _drop_db() -> None:
    import asyncpg

    admin = await asyncpg.connect(SUPER_DSN)
    try:
        statements = {"drop": f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)'}
        await admin.execute(statements["drop"])
    finally:
        await admin.close()


@pytest.fixture(scope="module")
def m020_dsn() -> str:
    import asyncpg

    try:
        return asyncio.run(_create_db())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres unavailable for the migration 020 scratch DB: {exc}")


async def _tenant_conn(tenant_id: str) -> asyncpg.Connection:
    import asyncpg

    conn = await asyncpg.connect(DSN)
    await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", tenant_id)
    return conn


def _insert_args(tenant_id: str, cache_key: str = CACHE_KEY) -> list[object]:
    return [
        cache_key,
        tenant_id,
        '{"unit_text_sha256": "%s"}' % ("b" * 64),
        '{"code": "billing"}',
        "qwen3:4b",
        "sha256:abc123",
    ]


async def test_insert_within_tenant_context_succeeds(m020_dsn: str) -> None:
    """RLS WITH CHECK admits a row whose tenant matches the GUC context."""
    conn = await _tenant_conn(TENANT_A)
    try:
        await conn.execute(_INSERT_SQL, *_insert_args(TENANT_A))
        row = await conn.fetchrow(
            "SELECT response, model_name FROM research_exact_cache WHERE cache_key = $1",
            CACHE_KEY,
        )
        assert row is not None
        # asyncpg returns jsonb as text without a codec.
        assert json.loads(str(dict(row)["response"])) == {"code": "billing"}
    finally:
        await conn.close()


async def test_update_and_delete_raise_immutability_trigger(m020_dsn: str) -> None:
    """Cache rows are write-once: UPDATE and DELETE raise through
    corpus.forbid_exact_cache_mutation — invalidation is by key change."""
    import asyncpg

    key = "b" * 64  # own row: tests share the module-scoped scratch DB
    conn = await _tenant_conn(TENANT_A)
    try:
        await conn.execute(_INSERT_SQL, *_insert_args(TENANT_A, key))
        with pytest.raises(asyncpg.PostgresError, match="immutable"):
            await conn.execute(
                "UPDATE research_exact_cache SET response = $1::jsonb WHERE cache_key = $2",
                '{"code": "other"}',
                key,
            )
        with pytest.raises(asyncpg.PostgresError, match="immutable"):
            await conn.execute("DELETE FROM research_exact_cache WHERE cache_key = $1", key)
    finally:
        await conn.close()


async def test_cross_tenant_select_sees_zero_rows(m020_dsn: str) -> None:
    """FORCE ROW LEVEL SECURITY: tenant B's context cannot read tenant A's
    cached rows even for an identical cache_key."""
    key = "c" * 64  # own row: tests share the module-scoped scratch DB
    conn = await _tenant_conn(TENANT_A)
    try:
        await conn.execute(_INSERT_SQL, *_insert_args(TENANT_A, key))
        # Read through the non-superuser probe role: a superuser (the app
        # role in the CI service image and on a Homebrew-style local server)
        # bypasses RLS and would see the foreign row.
        await conn.execute(f"SET ROLE {RLS_PROBE_ROLE}")
        try:
            await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", TENANT_B)
            count = await conn.fetchval(
                "SELECT count(*) FROM research_exact_cache WHERE cache_key = $1", key
            )
            assert count == 0
            # The row is visible to the probe in its own tenant on the same
            # connection.
            await conn.execute("SELECT set_config('app.current_tenant_id', $1, false)", TENANT_A)
            count = await conn.fetchval(
                "SELECT count(*) FROM research_exact_cache WHERE cache_key = $1", key
            )
            assert count == 1
        finally:
            await conn.execute("RESET ROLE")
    finally:
        await conn.close()


async def test_rollback_020_drops_cleanly_and_migration_reapplies(m020_dsn: str) -> None:
    """rollback_020 drops table + trigger function without error, and the
    migration can be re-applied afterwards (pure derived artifact)."""
    import asyncpg

    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute(ROLLBACK_020.read_text(encoding="utf-8"))
        assert await conn.fetchval("SELECT to_regclass('research_exact_cache')") is None
        assert (
            await conn.fetchval("SELECT to_regprocedure('corpus.forbid_exact_cache_mutation()')")
            is None
        )
        # Re-applying recreates an empty cache.
        await conn.execute(MIGRATION_020.read_text(encoding="utf-8"))
        assert await conn.fetchval("SELECT to_regclass('research_exact_cache')") is not None
        assert await conn.fetchval("SELECT count(*) FROM research_exact_cache") == 0
    finally:
        await conn.close()
