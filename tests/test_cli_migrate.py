"""Issue #348 scope 3: ``corpus-kb migrate``.

The DuckDB scratch file proves apply-once idempotence end to end with no
server. The Postgres leg (``requires_postgres``) replays the issue's
check on a scratch pre-043 database: 037..044 apply once, a second run
applies nothing, and the superuser handover leaves every table owned by
the app role.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from corpus_kb._setup.migrate import run_migrations
from corpus_kb._setup.migrate_report import EXTENSION_GATED_MIGRATIONS, MigrateReport
from corpus_kb._setup.store_width import substitute_dims
from corpus_kb.cli import app
from corpus_kb.errors import ConfigError

asyncpg = pytest.importorskip("asyncpg")

runner = CliRunner()


def _duckdb_dsn(tmp_path: Path) -> str:
    return "duckdb:///" + (tmp_path / "scratch.duckdb").as_posix()


async def test_duckdb_scratch_migrates_exactly_once(tmp_path: Path) -> None:
    dsn = _duckdb_dsn(tmp_path)
    first = await run_migrations(dsn)
    assert first.backend == "duckdb"
    assert first.pending, "a fresh file has pending migrations"
    assert first.applied_now == first.pending
    second = await run_migrations(dsn)
    assert second.pending == []
    assert second.applied_now == []


async def test_dry_run_applies_nothing(tmp_path: Path) -> None:
    dsn = _duckdb_dsn(tmp_path)
    plan = await run_migrations(dsn, dry_run=True)
    assert plan.dry_run is True
    assert plan.pending
    assert plan.applied_now == []
    real = await run_migrations(dsn)
    assert real.applied_now == plan.pending


def test_cli_migrate_dry_run_json(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)  # keep the repo config.yaml out of discovery
    result = runner.invoke(app, ["migrate", "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["backend"] == "duckdb"
    assert report["dry_run"] is True
    assert report["pending"]


def test_cli_migrate_json_reports_applied(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["dry_run"] is False
    assert report["applied_now"] == report["pending"]


def test_cli_migrate_missing_overlay_exits_non_zero(tmp_path: Path, monkeypatch: Any) -> None:
    """The scope-2 Check: a missing overlay path exits non-zero."""
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    monkeypatch.setenv("CORPUS_KB_CONFIG_OVERLAY", str(tmp_path / "nope.yaml"))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate", "--dry-run"])
    assert result.exit_code != 0
    assert "not found" in result.output


def test_cli_migrate_rejects_bad_session_setting(tmp_path: Path, monkeypatch: Any) -> None:
    """Session settings reach SQL only through a strict allow-list."""
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate", "--work-mem", "1GB; DROP SCHEMA public"])
    assert result.exit_code != 0
    assert "Invalid migration session setting" in result.output


def test_cli_migrate_refuses_maintenance_work_mem_on_duckdb(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The Postgres-only session setting is refused on a DuckDB target.

    DuckDB migrations never read it, so the old silent ignore hid a no-op
    flag. The refusal is the taxonomy's ConfigError (exit 3).
    """
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate", "--dry-run", "--maintenance-work-mem", "1GB"])
    assert result.exit_code == 3, result.output
    assert "Postgres" in result.output
    assert "DuckDB" in result.output


# ---------------------------------------------------------------------------
# The human report and the honest exit codes (issue #348 adapter legs).
# ---------------------------------------------------------------------------


def test_cli_migrate_human_report_applies_then_answers_up_to_date(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The default report is human text; a second run says so honestly."""
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate"])
    assert result.exit_code == 0, result.output
    assert "Backend: duckdb" in result.output
    assert "Applied now:" in result.output

    result = runner.invoke(app, ["migrate"])
    assert result.exit_code == 0, result.output
    assert "Nothing to apply. The database is up to date." in result.output


def test_cli_migrate_dry_run_human_report_lists_pending(tmp_path: Path, monkeypatch: Any) -> None:
    """The human dry run lists the pending set and applies nothing."""
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["migrate", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Pending:" in result.output
    assert "Dry run. Nothing was applied." in result.output


def test_cli_migrate_without_any_database_exits_3(tmp_path: Path, monkeypatch: Any) -> None:
    """No env DSN and no configured string: one clear line, exit 3."""
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    import corpus_kb.config as config_mod

    monkeypatch.setattr(config_mod, "load_config", lambda: {"database": {}})
    result = runner.invoke(app, ["migrate"])
    assert result.exit_code == 3
    assert "No database found" in result.output


def test_cli_migrate_typed_failure_maps_its_exit_code(tmp_path: Path, monkeypatch: Any) -> None:
    """A taxonomy failure from the runner exits with the taxonomy's code."""
    import corpus_kb._setup.migrate as migrate_mod
    from corpus_kb.errors import ConfigError

    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise ConfigError("the scratch migration runner failed on purpose")

    monkeypatch.setattr(migrate_mod, "run_migrations", boom)
    result = runner.invoke(app, ["migrate"])
    assert result.exit_code == 3
    assert "the scratch migration runner failed on purpose" in result.output


# ---------------------------------------------------------------------------
# Extension-gated skip (issue #508): the probe, the report field, the CLI.
# ---------------------------------------------------------------------------

#: Limit note (issue #508, found while fixing): a truly EMPTY database cannot
#: run ``corpus-kb migrate`` alone — the base schema loads first through
#: ``apply_schema`` / ``corpus-kb setup``. That predates this fix. The conn
#: double below models a database that bootstrap step already ran on.


class _FakeExtensionTransaction:
    """The async context manager shape asyncpg's transaction() returns."""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc_info: object) -> None:
        return None


class _FakeExtensionConn:
    """Postgres conn double: in-memory extension list and migration ledger.

    Statement text is recorded, never parsed, so the DDL inside any
    migration file is irrelevant; only the probe answer and the ledger
    matter.
    """

    def __init__(self, available: set[str], applied: list[str] | None = None) -> None:
        self._available = available
        self._applied = list(applied or [])
        self.recorded: list[str] = []
        self.closed = False

    async def execute(self, sql: str, *args: object) -> str:
        if "INSERT INTO corpus.schema_migrations" in sql and args:
            self.recorded.append(str(args[0]))
        return "OK"

    async def fetch(self, sql: str, *args: object) -> list[dict[str, object]]:
        if "pg_available_extensions" in sql:
            return [{"name": name} for name in sorted(self._available)]
        if "schema_migrations" in sql:
            return [{"filename": name} for name in self._applied]
        return []

    async def fetchval(self, sql: str, *args: object) -> int:
        return 0

    def transaction(self) -> _FakeExtensionTransaction:
        return _FakeExtensionTransaction()

    async def close(self) -> None:
        self.closed = True


async def _run_postgres_with(
    conn: _FakeExtensionConn, monkeypatch: Any, **kwargs: Any
) -> MigrateReport:
    """Run the Postgres migrations against the conn double (no server)."""
    import corpus_kb._setup.migrate_postgres as postgres_mod

    async def fake_connect(_dsn: str) -> _FakeExtensionConn:
        return conn

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    return await postgres_mod.run_postgres_migrations("postgresql://double/test", **kwargs)


async def test_missing_extensions_skip_gated_and_apply_the_rest(monkeypatch: Any) -> None:
    """No AGE/pgml on the server: 004/005 skip and everything else applies."""
    conn = _FakeExtensionConn(available=set())
    report = await _run_postgres_with(conn, monkeypatch)
    assert report.backend == "postgres"
    assert report.skipped_extension_gated == ["004_enable_age.sql", "005_enable_pgml.sql"]
    assert not (set(report.pending) & EXTENSION_GATED_MIGRATIONS)
    assert "040_entities_doc_link_no_fk.sql" in report.applied_now
    assert "045_entity_id_aliases.sql" in report.applied_now
    assert not (set(conn.recorded) & EXTENSION_GATED_MIGRATIONS)
    assert set(report.applied_now) == set(conn.recorded)


async def test_only_the_missing_extension_skips(monkeypatch: Any) -> None:
    """AGE present, pgml missing: 004 applies and only 005 skips."""
    conn = _FakeExtensionConn(available={"age"})
    report = await _run_postgres_with(conn, monkeypatch)
    assert report.skipped_extension_gated == ["005_enable_pgml.sql"]
    assert "004_enable_age.sql" in report.applied_now


async def test_full_extension_server_applies_both_gated(monkeypatch: Any) -> None:
    """The docker path: with AGE and pgml present, 004/005 still apply."""
    conn = _FakeExtensionConn(available={"age", "pgml"})
    report = await _run_postgres_with(conn, monkeypatch)
    assert report.skipped_extension_gated == []
    assert "004_enable_age.sql" in report.applied_now
    assert "005_enable_pgml.sql" in report.applied_now


async def test_dry_run_lists_skipped_separately_from_pending(monkeypatch: Any) -> None:
    """A dry run classifies the gated set; nothing applies or records."""
    conn = _FakeExtensionConn(available=set())
    report = await _run_postgres_with(conn, monkeypatch, dry_run=True)
    assert report.dry_run is True
    assert report.applied_now == []
    assert conn.recorded == []
    assert report.skipped_extension_gated == ["004_enable_age.sql", "005_enable_pgml.sql"]
    assert "004_enable_age.sql" not in report.pending


async def _report_with_one_skip(*args: Any, **kwargs: Any) -> MigrateReport:
    """A finished Postgres run that skipped the pgml-gated migration."""
    return MigrateReport(
        "postgres",
        ["001_corpus_schema.sql"],
        [],
        [],
        False,
        skipped_extension_gated=["005_enable_pgml.sql"],
    )


def test_cli_migrate_json_lists_skipped_extension_gated(tmp_path: Path, monkeypatch: Any) -> None:
    """--json carries skipped_extension_gated; skipped names are not pending."""
    import corpus_kb._setup.migrate as migrate_mod

    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(migrate_mod, "run_migrations", _report_with_one_skip)
    result = runner.invoke(app, ["migrate", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["skipped_extension_gated"] == ["005_enable_pgml.sql"]
    assert payload["pending"] == []


def test_cli_migrate_human_report_prints_skipped_line(tmp_path: Path, monkeypatch: Any) -> None:
    """Success-with-skips exits 0 and prints the skipped names, not an error."""
    import corpus_kb._setup.migrate as migrate_mod

    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", _duckdb_dsn(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(migrate_mod, "run_migrations", _report_with_one_skip)
    result = runner.invoke(app, ["migrate"])
    assert result.exit_code == 0, result.output
    assert "Skipped" in result.output
    assert "005_enable_pgml.sql" in result.output
    # The schema is NOT fully applied when files were skipped, so the
    # completion line must not claim the database is up to date.
    assert "Nothing to apply. The database is up to date." not in result.output
    assert "Nothing left to apply." in result.output


def test_enable_migration_files_are_pinned_in_the_gated_map() -> None:
    """Every enable_* migration maps to its extension, except stock 003.

    A rename or a new ``NNN_enable_*.sql`` file fails loudly here until
    the gated map in ``migrate_report.py`` gains the entry. 003 is the
    exception: it installs the stock vector and uuid-ossp extensions a
    plain Postgres can create, so it is not gated.
    """
    from corpus_kb._setup.migrate_report import GATED_MIGRATION_EXTENSIONS

    enable_files = {p.name for p in _numbered_migrations() if "_enable_" in p.name}
    assert enable_files - {"003_enable_extensions.sql"} == set(GATED_MIGRATION_EXTENSIONS)


class _FakeGuardConn:
    """Stand-in for the guard's one probe: count of non-null old vectors."""

    def __init__(self, count: int) -> None:
        self._count = count

    async def fetchval(self, _sql: str) -> int:
        return self._count


async def test_025_guard_refuses_stored_vectors() -> None:
    """The 0.6.0 guard: refuse while the old vector column holds rows."""
    from corpus_kb._setup.migrate_admin import refuse_025_with_embeddings

    with pytest.raises(ConfigError) as excinfo:
        await refuse_025_with_embeddings(_FakeGuardConn(42), ["025_halfvec_2560.sql"], False)
    message = str(excinfo.value)
    assert "42" in message
    assert "--reset-embeddings" in message
    # No pending 025, an empty column, or --reset-embeddings all proceed.
    await refuse_025_with_embeddings(_FakeGuardConn(42), [], False)
    await refuse_025_with_embeddings(_FakeGuardConn(0), ["025_halfvec_2560.sql"], False)
    await refuse_025_with_embeddings(_FakeGuardConn(7), ["025_halfvec_2560.sql"], True)


class _NoOldColumnConn:
    """Guard probe double: the pre-025 table itself is gone."""

    def __init__(self) -> None:
        self.probes = 0

    async def fetchval(self, _sql: str) -> int:
        import asyncpg

        self.probes += 1
        raise asyncpg.PostgresError('relation "chunks_vectors" does not exist')


async def test_025_guard_probes_a_missing_table_silently() -> None:
    """No old vector table: the guard moves on instead of crashing."""
    from corpus_kb._setup.migrate_admin import refuse_025_with_embeddings

    conn = _NoOldColumnConn()
    await refuse_025_with_embeddings(conn, ["025_halfvec_2560.sql"], False)
    assert conn.probes == 1


class _RecordingAdminConn:
    """The superuser-connection contract of hand_over_to_app_role."""

    def __init__(self, su_oid: int | None, app_oid: int | None) -> None:
        self._oids = {"corpus_super": su_oid, "corpus_user": app_oid}
        self.executed: list[str] = []
        self.objects = [
            {"obj": "public.documents", "relkind": "r"},
            {"obj": "public.documents_doc_id_seq", "relkind": "S"},
            {"obj": "corpus.chunk_stats", "relkind": "v"},
        ]
        self.functions = [{"obj": "public.refresh_stats()"}]

    async def fetchval(self, sql: str, *args: object) -> int | None:
        if "pg_roles" in sql:
            return self._oids.get(str(args[0]))
        return None

    async def fetch(self, sql: str, *args: object) -> list[dict[str, Any]]:
        if "regclass" in sql:
            return list(self.objects)
        if "regprocedure" in sql:
            return list(self.functions)
        return []

    async def execute(self, sql: str) -> None:
        self.executed.append(sql)


async def test_hand_over_moves_objects_and_grants() -> None:
    """Every object kind gets its ALTER verb; grants cover both schemas."""
    from corpus_kb._setup.migrate_admin import hand_over_to_app_role

    conn = _RecordingAdminConn(su_oid=10, app_oid=11)
    await hand_over_to_app_role(conn, "corpus_super", "corpus_user")
    verbs = [sql.split()[0] + " " + sql.split()[1] for sql in conn.executed]
    assert verbs[0] == "ALTER TABLE"
    assert verbs[1] == "ALTER SEQUENCE"
    assert verbs[2] == "ALTER VIEW"
    assert "ALTER FUNCTION public.refresh_stats() OWNER TO" in conn.executed[3]
    grants = [
        sql for sql in conn.executed if sql.startswith("GRANT") or "DEFAULT PRIVILEGES" in sql
    ]
    assert len(grants) == 10  # 2 schemas x (usage + tables + sequences + 2 defaults)
    assert 'GRANT USAGE ON SCHEMA "public" TO "corpus_user"' in conn.executed


async def test_hand_over_answers_silently_without_an_app_role() -> None:
    """An empty app role moves nothing and runs no SQL."""
    from corpus_kb._setup.migrate_admin import hand_over_to_app_role

    conn = _RecordingAdminConn(su_oid=10, app_oid=None)
    await hand_over_to_app_role(conn, "corpus_super", "")
    assert conn.executed == []


async def test_dsn_role_reads_the_user_and_survives_junk() -> None:
    """The DSN user drives the hand-over roles; junk answers empty."""
    from corpus_kb._setup.migrate_admin import dsn_role

    assert dsn_role("postgresql://corpus_user:pw@localhost:5432/corpus_kb") == "corpus_user"
    assert dsn_role("postgresql://corpus%2Bops:pw@localhost/db") == "corpus+ops"
    assert dsn_role("postgresql://localhost/db") == ""
    assert dsn_role("postgresql://[::1:5432/db") == ""  # unparseable bracket


def test_session_setting_names_are_strictly_shaped() -> None:
    """The allow-list refuses names and values outside its shape."""
    from corpus_kb._setup.migrate_admin import validate_session_settings

    validate_session_settings({"work_mem": "1GB"})  # no raise
    with pytest.raises(ConfigError):
        validate_session_settings({"work mem": "1GB"})
    with pytest.raises(ConfigError):
        validate_session_settings({"work_mem": "1GB; DROP SCHEMA"})


# ---------------------------------------------------------------------------
# Postgres leg: the issue's pre-043 scratch-database check.
# ---------------------------------------------------------------------------

#: Migrations above this number are the "pending" set of a pre-043 database.
_PRE_043 = 36


def _numbered_migrations() -> list[Path]:
    return sorted(
        p
        for p in (
            Path(__file__).resolve().parent.parent / "src" / "corpus_kb" / "migrations"
        ).iterdir()
        if p.is_file() and p.suffix == ".sql" and p.name[0].isdigit()
    )


async def _bootstrap_pre_043(db_name: str) -> str:
    """A scratch database at the pre-043 shape: schema + 001..036.

    The schema and the early migrations run as the APP role, so the
    app role owns the base tables exactly like a real study database;
    the superuser leg then only owns what IT creates (037+).
    """
    import asyncpg
    import research_db

    from corpus_kb._setup.migrate_postgres import ensure_migrations_table
    from corpus_kb._setup.schema_apply import EXTENSION_GATED_MIGRATIONS, packaged_schema_path
    from tests.research_db import BASE_DSN, super_dsn_for

    # DDL identifiers cannot be bound. Guard the name first, then key the
    # statement, like tests/research_db.py does.
    if not re.fullmatch(r"[a-z_0-9]+", db_name):
        raise ValueError(f"scratch database name must be a bare identifier: {db_name!r}")
    admin = await asyncpg.connect(super_dsn_for("postgres"))
    try:
        statements = {"create": f'CREATE DATABASE "{db_name}" OWNER {research_db._PG_USER}'}
        await admin.execute(statements["create"])
    finally:
        await admin.close()
    superconn = await asyncpg.connect(super_dsn_for(db_name))
    try:
        await superconn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await superconn.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
    finally:
        await superconn.close()

    app_dsn = f"{BASE_DSN}/{db_name}"
    conn = await asyncpg.connect(app_dsn)
    try:
        # The bootstrap replays the legacy 2560 regime raw: the files carry
        # the __EMBEDDING_DIMS__ placeholder, so substitute it like the
        # migration runners do.
        await conn.execute(
            substitute_dims(packaged_schema_path().read_text(encoding="utf-8"), 2560)
        )
        await ensure_migrations_table(conn)
        for path in _numbered_migrations():
            number = int(path.name.split("_", 1)[0])
            if number > _PRE_043:
                continue
            if path.name in EXTENSION_GATED_MIGRATIONS:
                # The issue's check names 037..043 as the pending set, which
                # is what a host WITH the extensions sees. Record the gated
                # pair as applied without executing, so hosts without AGE/
                # pgml (this machine) replay the same pending set.
                await conn.execute(
                    "INSERT INTO corpus.schema_migrations (filename) VALUES ($1) "
                    "ON CONFLICT DO NOTHING",
                    path.name,
                )
                continue
            await conn.execute(substitute_dims(path.read_text(encoding="utf-8"), 2560))
            await conn.execute(
                "INSERT INTO corpus.schema_migrations (filename) VALUES ($1) "
                "ON CONFLICT DO NOTHING",
                path.name,
            )
    finally:
        await conn.close()
    return app_dsn


@pytest.mark.requires_postgres
async def test_pre043_scratch_applies_037_to_044_once() -> None:
    """The issue Check: 037..046 apply, a second run applies nothing."""
    import os

    from tests.research_db import super_dsn_for

    # A DEDICATED rehearsal name: research_db's DB_NAME is the session
    # fixture's database, and a drop here would strand every later
    # research_dsn consumer in the run.
    db_name = f"corpus_kb_migr_{os.getpid() % 100000}_test"

    async def _drop_rehearsal() -> None:
        admin = await asyncpg.connect(super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        finally:
            await admin.close()

    await _drop_rehearsal()
    app_dsn = await _bootstrap_pre_043(db_name)
    try:
        first = await run_migrations(app_dsn)
        assert first.backend == "postgres"
        assert first.pending == [
            "037_ingest_queue.sql",
            "038_ingest_queue_progress.sql",
            "040_entities_doc_link_no_fk.sql",
            "041_inplace_update_indexes.sql",
            "043_project_tables_registry.sql",
            "044_ingest_ledger_doc_repair.sql",
            "045_entity_id_aliases.sql",
            "046_embedding_cache.sql",
            "047_store_meta.sql",
            "048_master_membership.sql",
            "049_master_topology.sql",
            "050_analysis_steps.sql",
            "051_source_type_backfill.sql",
            "052_coding_grade_columns.sql",
            # PORT-01: the master catalog migration joins the tail.
            "053_master_catalog.sql",
            # SYNC-04: the content-identity side table joins the tail.
            "054_document_content_sha.sql",
            # SYNC-09: the parallel 2560 research plane joins the tail.
            "055_research_embeddings_2560.sql",
            # Issue #548: the embedding cache key becomes (sha256, model).
            "056_embedding_cache_composite_pk.sql",
        ]
        assert first.applied_now == first.pending
        second = await run_migrations(app_dsn)
        assert second.pending == []
        assert second.applied_now == []
    finally:
        await _drop_rehearsal()


@pytest.mark.requires_postgres
async def test_superuser_run_hands_ownership_to_app_role() -> None:
    """With --superuser-dsn the app role ends up owning every table."""
    import os

    import asyncpg
    import research_db

    from tests.research_db import super_dsn_for

    db_name = f"corpus_kb_own_{os.getpid() % 100000}_test"

    async def _drop_own() -> None:
        admin = await asyncpg.connect(super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        finally:
            await admin.close()

    await _drop_own()
    app_dsn = await _bootstrap_pre_043(db_name)
    try:
        report = await run_migrations(app_dsn, superuser_dsn=super_dsn_for(db_name))
        assert report.applied_now == report.pending
        conn = await asyncpg.connect(app_dsn)
        try:
            rows = await conn.fetch(
                "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname IN ('public', 'corpus')"
            )
            owners = {row["tableowner"] for row in rows}
            # The app role is the migration runner's connecting role
            # (env-derived, program rule 20).
            assert owners == {research_db._PG_USER}
        finally:
            await conn.close()
    finally:
        await _drop_own()


@pytest.mark.requires_postgres
async def test_session_settings_take_effect() -> None:
    """work_mem reaches the migration session (0.6.0 needed 1GB)."""
    # A DEDICATED scratch name: research_db's DB_NAME is the session
    # fixture's database, and a drop/create here would pull the floor out
    # from under every later research_dsn consumer in the run.
    import os

    import asyncpg
    import research_db

    from corpus_kb._setup.migrate_admin import apply_session_settings
    from tests.research_db import super_dsn_for

    db_name = f"corpus_kb_sess_{os.getpid() % 100000}_test"
    dsn = f"{research_db.BASE_DSN}/{db_name}"

    async def _create() -> None:
        admin = await asyncpg.connect(super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
            await admin.execute(f'CREATE DATABASE "{db_name}" OWNER {research_db._PG_USER}')
        finally:
            await admin.close()
        su = await asyncpg.connect(super_dsn_for(db_name))
        try:
            await su.execute("CREATE EXTENSION IF NOT EXISTS vector")
        finally:
            await su.close()
        from corpus_kb._setup.schema_apply import apply_schema

        await apply_schema(dsn)

    async def _drop() -> None:
        admin = await asyncpg.connect(super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        finally:
            await admin.close()

    await _create()
    try:
        conn = await asyncpg.connect(dsn)
        try:
            await apply_session_settings(conn, {"work_mem": "64MB"})
            assert await conn.fetchval("SHOW work_mem") == "64MB"
        finally:
            await conn.close()
        with pytest.raises(ConfigError):
            await run_migrations(dsn, session_settings={"work_mem": "nope drop"})
    finally:
        await _drop()


@pytest.mark.requires_postgres
async def test_migrate_refuses_an_empty_database_then_quickstart_bootstraps_it() -> None:
    """An empty database gets one actionable refusal, then the normal path.

    RCA: ``migrate`` applies only the numbered migrations, and they build
    on storage/schema.sql. On a fresh database migration 007 died with
    ``relation "chunks" does not exist`` after 001..006 had been recorded,
    which left a half-migrated database behind. The guard refuses before
    anything is written; the documented bootstrap (quickstart/setup, the
    same ``apply_schema`` handler) then makes the normal run a clean no-op.
    """
    import os

    import research_db

    from corpus_kb._setup.schema_apply import apply_schema
    from tests.research_db import super_dsn_for

    db_name = f"corpus_kb_empty_{os.getpid() % 100000}_test"
    dsn = f"{research_db.BASE_DSN}/{db_name}"

    async def _drop() -> None:
        admin = await asyncpg.connect(super_dsn_for("postgres"))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        finally:
            await admin.close()

    await _drop()
    admin = await asyncpg.connect(super_dsn_for("postgres"))
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}" OWNER {research_db._PG_USER}')
    finally:
        await admin.close()
    su = await asyncpg.connect(super_dsn_for(db_name))
    try:
        await su.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await su.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
    finally:
        await su.close()
    try:
        with pytest.raises(ConfigError, match="corpus-kb quickstart"):
            await run_migrations(dsn)
        conn = await asyncpg.connect(dsn)
        try:
            # The refusal lands before any migration, so the ledger is absent.
            assert await conn.fetchval("SELECT to_regclass('corpus.schema_migrations')") is None
        finally:
            await conn.close()
        await apply_schema(dsn)
        first = await run_migrations(dsn)
        assert first.backend == "postgres"
        # apply_schema always skips the extension-gated files, so on a host
        # that ships AGE/pgml this run applies them. Either way the next run
        # is the no-op that proves the normal path is healthy.
        second = await run_migrations(dsn)
        assert second.pending == []
        assert second.applied_now == []
    finally:
        await _drop()
