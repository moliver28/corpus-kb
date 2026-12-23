"""Tests for the SQL migration runner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from corpus_kb._setup.migrate import run_migrations
from corpus_kb._setup.migrate_postgres import prepare_age_session

if TYPE_CHECKING:
    import asyncpg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "src" / "corpus_kb" / "migrations"
AGE_MIGRATION = MIGRATIONS_DIR / "004_enable_age.sql"
PGML_MIGRATION = MIGRATIONS_DIR / "005_enable_pgml.sql"

CODING_MIGRATIONS = [
    MIGRATIONS_DIR / "012_coding_schema.sql",
    MIGRATIONS_DIR / "013_force_rls_coding.sql",
    MIGRATIONS_DIR / "014_codebook_versions_unique.sql",
    MIGRATIONS_DIR / "015_chunk_signals_upsert.sql",
]
CODING_ROLLBACKS = [
    MIGRATIONS_DIR / "rollback_012_coding_schema.sql",
    MIGRATIONS_DIR / "rollback_013_force_rls_coding.sql",
    MIGRATIONS_DIR / "rollback_014_codebook_versions_unique.sql",
    MIGRATIONS_DIR / "rollback_015_chunk_signals_upsert.sql",
]
CODING_TABLES = [
    "code_registry",
    "codebook_versions",
    "code_keywords",
    "chunk_signals",
    "chunk_keyword_hits",
    "answer_ctx_vectors",
    "batch_status",
    "chunk_codes",
    "final_codes",
    "chunk_status",
    "doc_extraction_audit",
    "coding_gate_decisions",
]
CODING_MIGRATION_NAMES = [p.name for p in CODING_MIGRATIONS]
PROBE_ROLE = "corpus_tenant_probe"


def _dsn() -> str:
    """Container-first DSN: CI and local probes point at 5433 via env var;
    the bare-metal default remains master's 5432."""
    return os.environ.get(
        "CORPUS_KB_DATABASE_URL",
        "postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb",
    )


#: Skip reason when the target database does not exist (3D000). These tests
#: rehearse the migration runner against a PERSISTENT live database — the
#: opposite of the throwaway harness — so an absent database is a
#: provisioning condition, not a product bug.
_LIVE_DB_REASON = (
    "the live migration-rehearsal database does not exist ({dsn}): {exc}. "
    "Create it (createdb) or point CORPUS_KB_DATABASE_URL at a provisioned database."
)


def _skip_when_db_absent(exc: Exception) -> None:
    pytest.skip(_LIVE_DB_REASON.format(dsn=_dsn(), exc=exc))


async def _connect() -> asyncpg.Connection:
    """Open the live connection; the requires_postgres marker gates reachability."""
    asyncpg = pytest.importorskip("asyncpg")

    try:
        conn = await asyncpg.connect(_dsn())
    except asyncpg.InvalidCatalogNameError as exc:
        _skip_when_db_absent(exc)
        raise  # unreachable: pytest.skip raises
    # The AGE session ritual (apache/age#2504): direct 004 execution calls
    # create_graph, which resolves graphid_ops through the search_path.
    await prepare_age_session(conn)
    return conn


async def _apply_coding_migrations(conn: asyncpg.Connection) -> None:
    """Ensure 012-015 are applied, tolerating extension-gated base migrations.

    004/005 need the AGE/pgml server packages; on hosts without them the runner
    aborts before reaching the coding migrations. If the coding schema is
    already present (the documented migration-rehearsal path: ops applies
    012-015 against a prepared database), the live assertions still run;
    otherwise the test skips with the runner's failure as the reason.
    """
    asyncpg = pytest.importorskip("asyncpg")

    try:
        await run_migrations(_dsn())
        return
    except (asyncpg.FeatureNotSupportedError, asyncpg.UndefinedFileError) as exc:
        present = await conn.fetchval(
            "SELECT count(*) FROM pg_class WHERE relname = ANY($1::text[])",
            CODING_TABLES,
        )
        if present != len(CODING_TABLES):
            pytest.skip(f"server extension unavailable, coding schema absent: {exc}")


async def _skip_unless_tables_owned(conn: asyncpg.Connection) -> None:
    """Skip loudly when the live coding tables belong to another role.

    The direct-SQL rehearsal re-runs 012-015 and their rollbacks by hand.
    Those files ALTER and DROP tables, and Postgres reserves that for the
    table owner. On a database provisioned by a different role (a CI-parity
    image, a leftover bootstrap user) the rehearsal cannot work, and the
    failure would be a privilege error, not a product bug.
    """
    foreign = await conn.fetch(
        """
        SELECT c.relname, pg_get_userbyid(c.relowner) AS owner
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relname = ANY($1::text[]) AND c.relkind = 'r'
          AND n.nspname = 'public'
          AND pg_get_userbyid(c.relowner) <> current_user
        ORDER BY c.relname
        """,
        CODING_TABLES,
    )
    if foreign:
        me = await conn.fetchval("SELECT current_user")
        detail = ", ".join(f"{r['relname']} (owner {r['owner']})" for r in foreign)
        pytest.skip(
            f"coding tables are not owned by {me}: {detail}. "
            "The DDL rehearsal needs the owner role."
        )


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_migration_idempotency() -> None:
    """Running migrations twice on the same database is a no-op."""
    asyncpg = pytest.importorskip("asyncpg")

    conn_str = _dsn()
    try:
        await run_migrations(conn_str)
        await run_migrations(conn_str)
    except (asyncpg.FeatureNotSupportedError, asyncpg.UndefinedFileError) as exc:
        # 004/005 require AGE/pgml server packages; absent here => service-gated.
        # Any other error class (syntax, duplicate graph) must fail the test.
        pytest.skip(f"server extension unavailable: {exc}")
    except asyncpg.InvalidCatalogNameError as exc:
        _skip_when_db_absent(exc)


def test_age_pgml_migrations_exist_and_match_runner_convention() -> None:
    """004/005 exist and are discovered by the migration runner's filename rule."""
    for path in (AGE_MIGRATION, PGML_MIGRATION):
        assert path.is_file(), f"missing migration: {path.name}"
        assert re.match(r"^\d+_", path.name), f"runner ignores {path.name}"
    names = sorted(p.name for p in MIGRATIONS_DIR.iterdir() if p.suffix == ".sql")
    assert names.index("004_enable_age.sql") < names.index("005_enable_pgml.sql")


def test_age_pgml_migrations_are_idempotent_sql() -> None:
    """Re-applying 004/005 must never error: IF NOT EXISTS + guarded create_graph."""
    age_sql = AGE_MIGRATION.read_text(encoding="utf-8").lower()
    pgml_sql = PGML_MIGRATION.read_text(encoding="utf-8").lower()
    assert "create extension if not exists age" in age_sql
    assert "create extension if not exists pgml" in pgml_sql
    # create_graph raises when the graph exists; it must be guarded by a
    # NOT EXISTS probe against the ag_catalog.ag_graph catalog.
    assert "create_graph" in age_sql
    assert "ag_catalog.ag_graph" in age_sql
    assert "not exists" in age_sql


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_age_pgml_migrations_apply_twice_on_live_db() -> None:
    """Executing each new migration's SQL twice directly succeeds (no tracking table)."""
    asyncpg = pytest.importorskip("asyncpg")

    conn = await _connect()
    try:
        for path in (AGE_MIGRATION, PGML_MIGRATION):
            sql = path.read_text(encoding="utf-8")
            try:
                await conn.execute(sql)
            except (asyncpg.FeatureNotSupportedError, asyncpg.UndefinedFileError) as exc:
                pytest.skip(f"extension not available on this server: {exc}")
            # Second apply must be a no-op success, not an error.
            await conn.execute(sql)
    finally:
        await conn.close()


def test_coding_migrations_exist_and_match_runner_convention() -> None:
    """012-015 exist in runner order; their rollbacks exist but are runner-exempt."""
    for path in CODING_MIGRATIONS:
        assert path.is_file(), f"missing migration: {path.name}"
        assert re.match(r"^\d+_", path.name), f"runner ignores {path.name}"
    names = sorted(p.name for p in MIGRATIONS_DIR.iterdir() if p.suffix == ".sql")
    order = [names.index(name) for name in CODING_MIGRATION_NAMES]
    assert order == sorted(order), f"coding migrations out of order: {CODING_MIGRATION_NAMES}"
    for path in CODING_ROLLBACKS:
        assert path.is_file(), f"missing rollback: {path.name}"
        # The runner only auto-applies ^\d+_ files; rollbacks must stay manual.
        assert not re.match(r"^\d+_", path.name), f"runner would auto-apply {path.name}"


def test_coding_migrations_are_idempotent_sql() -> None:
    """Re-applying 012-015 must never error at the SQL level."""
    schema_sql = CODING_MIGRATIONS[0].read_text(encoding="utf-8").lower()
    # 012 re-creates objects: every CREATE INDEX/TABLE must be IF NOT EXISTS,
    # policies must be guarded by an exception handler.
    assert "create table if not exists code_registry" in schema_sql
    assert "create index if not exists" in schema_sql
    assert "exception when others" in schema_sql
    # 014 adds a constraint only when absent; 015 drops-then-recreates its key.
    unique_sql = CODING_MIGRATIONS[2].read_text(encoding="utf-8").lower()
    assert "if not exists" in unique_sql
    upsert_sql = CODING_MIGRATIONS[3].read_text(encoding="utf-8").lower()
    assert "drop constraint if exists chunk_signals_pkey" in upsert_sql
    assert "drop trigger if exists chunk_signals_append_only_trigger" in upsert_sql


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_coding_migrations_apply_twice_on_live_db() -> None:
    """Executing each coding migration's SQL directly a second time succeeds."""
    conn = await _connect()
    try:
        await _skip_unless_tables_owned(conn)
        await _apply_coding_migrations(conn)
        for path in CODING_MIGRATIONS:
            sql = path.read_text(encoding="utf-8")
            await conn.execute(sql)
            # Second apply must be a no-op success, not an error.
            await conn.execute(sql)
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_coding_rls_forced_and_tenant_scoped_on_live_db() -> None:
    """All coding tables are FORCE RLS and opaque to a non-owner tenant role."""
    asyncpg = pytest.importorskip("asyncpg")

    conn = await _connect()
    try:
        await _apply_coding_migrations(conn)
        rows = await conn.fetch(
            """
            SELECT relname, relrowsecurity, relforcerowsecurity
            FROM pg_class
            WHERE relname = ANY($1::text[])
            """,
            CODING_TABLES,
        )
        assert len(rows) == len(CODING_TABLES), "some coding tables are missing"
        for row in rows:
            assert row["relrowsecurity"] is True, f"{row['relname']} not RLS-enabled"
            assert row["relforcerowsecurity"] is True, f"{row['relname']} not FORCE RLS"

        # Probe: a non-owner role sees zero rows of another tenant's data.
        # USAGE on the schema is not guaranteed: hardened hosts revoke it
        # from PUBLIC, which hides every table from the probe role.
        grants = " ".join(
            [f"GRANT USAGE ON SCHEMA public TO {PROBE_ROLE};"]
            + [f"GRANT SELECT ON {table} TO {PROBE_ROLE};" for table in CODING_TABLES]
        )
        await conn.execute(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{PROBE_ROLE}') THEN
                    CREATE ROLE {PROBE_ROLE} NOLOGIN;
                END IF;
                BEGIN
                    EXECUTE 'GRANT {PROBE_ROLE} TO ' || quote_ident(current_user);
                EXCEPTION WHEN OTHERS THEN
                    RAISE WARNING 'could not grant membership: %', SQLERRM;
                END;
            END $$;
            {grants}
            """
        )
        try:
            statements = {"stmt": f"SET ROLE {PROBE_ROLE}"}
            await conn.execute(statements["stmt"])
        except asyncpg.InsufficientPrivilegeError:
            pytest.skip("cannot SET ROLE to the non-owner probe role")
        try:
            await conn.execute("SET app.current_tenant_id = '00000000-0000-0000-0000-000000000009'")
            count = await conn.fetchval("SELECT count(*) FROM code_registry")
            assert count == 0, "non-owner role saw rows belonging to another tenant"
        finally:
            await conn.execute("RESET ROLE")
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.requires_postgres
async def test_coding_migrations_rollback_and_reapply_on_live_db() -> None:
    """Rollback 015->012 drops the coding domain; re-running migrations restores it."""
    asyncpg = pytest.importorskip("asyncpg")

    conn = await _connect()
    try:
        await _skip_unless_tables_owned(conn)
        await _apply_coding_migrations(conn)

        for path in reversed(CODING_ROLLBACKS):
            await conn.execute(path.read_text(encoding="utf-8"))
        leftovers = await conn.fetchval(
            "SELECT count(*) FROM pg_class WHERE relname = ANY($1::text[])",
            CODING_TABLES,
        )
        assert leftovers == 0, "coding tables survived the rollback chain"

        # The runner still lists 012-015 as applied; a manual rollback must
        # clear those rows or the re-apply would be skipped as a no-op.
        await conn.execute(
            "DELETE FROM corpus.schema_migrations WHERE filename = ANY($1::text[])",
            CODING_MIGRATION_NAMES,
        )
        try:
            await run_migrations(_dsn())
        except (asyncpg.FeatureNotSupportedError, asyncpg.UndefinedFileError):
            # Service-gated hosts (no AGE/pgml) re-apply the coding domain
            # via the direct migration-rehearsal path.
            for path in CODING_MIGRATIONS:
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute(
                    "INSERT INTO corpus.schema_migrations (filename) VALUES ($1)"
                    " ON CONFLICT DO NOTHING",
                    path.name,
                )

        forced = await conn.fetch(
            """
            SELECT relname
            FROM pg_class
            WHERE relname = ANY($1::text[])
              AND relrowsecurity AND relforcerowsecurity
            """,
            CODING_TABLES,
        )
        assert len(forced) == len(CODING_TABLES), "re-applied coding tables lack FORCE RLS"

        # Re-apply idempotency holds after a full rollback/re-apply cycle.
        await conn.execute(CODING_MIGRATIONS[0].read_text(encoding="utf-8"))
    finally:
        await conn.close()


class _StubConn:
    """A connection stand-in: one canned result per executed SQL text."""

    def __init__(self, raise_on_load: Exception | None) -> None:
        self._raise_on_load = raise_on_load
        self.executed: list[str] = []

    async def execute(self, sql: str) -> str:
        self.executed.append(sql)
        if sql == "LOAD 'age'" and self._raise_on_load is not None:
            raise self._raise_on_load
        return "OK"


@pytest.mark.asyncio
async def test_prepare_age_session_tolerates_absent_and_denied_library() -> None:
    """A missing or forbidden AGE library returns False and touches nothing.

    CI hosts and least-privilege roles (a bare-metal ``corpus_user`` may not
    LOAD arbitrary libraries) both take the False path: no search_path SET,
    no exception out of the runner.
    """
    asyncpg = pytest.importorskip("asyncpg")

    absent = _StubConn(asyncpg.UndefinedFileError("library age not found"))
    assert await prepare_age_session(absent) is False
    assert absent.executed == ["LOAD 'age'"]

    denied = _StubConn(asyncpg.InsufficientPrivilegeError("access to library age is not allowed"))
    assert await prepare_age_session(denied) is False
    assert denied.executed == ["LOAD 'age'"]

    ready = _StubConn(None)
    assert await prepare_age_session(ready) is True
    assert ready.executed == ["LOAD 'age'", 'SET search_path = "$user", public, ag_catalog']


def test_absent_live_db_skip_names_the_provisioning_condition() -> None:
    """The absent-database skip names the DSN and the provisioning fix.

    A persistent live-rehearsal database is environment, not product: the
    skip reason must guide, or a green-with-skips run hides why the
    rehearsal never ran (issue #358 convention).
    """
    import asyncpg

    with pytest.raises(pytest.skip.Exception) as excinfo:
        _skip_when_db_absent(
            asyncpg.InvalidCatalogNameError(f'database "{_dsn().rsplit("/", 1)[1]}" does not exist')
        )
    message = str(excinfo.value)
    assert "live migration-rehearsal database" in message
    assert "does not exist" in message
    assert "createdb" in message
    assert "CORPUS_KB_DATABASE_URL" in message
