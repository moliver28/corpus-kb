"""Throwaway-database harness for the research tests.

Mirrors the spike: creates a scratch database (OWNER corpus_user, extensions
as superuser), applies storage/schema.sql + the numbered migrations through
the SHARED bootstrap (corpus_kb._setup.schema_apply — quickstart uses the
same code, so the two cannot drift), skipping the extension-gated
004/005, and drops it after the session. Requires Postgres; tests using
it are marked requires_postgres and auto-skip where no Postgres service
exists (the ubuntu CI leg carries one; windows/macos skip).

The connection settings are env-derived (storage portability program rule
20) so the CI Postgres service and a local compose stack both work:
POSTGRES_HOST / POSTGRES_PORT / POSTGRES_USER / POSTGRES_PASSWORD carry the
app role, POSTGRES_SUPERUSER / POSTGRES_SUPERUSER_PASSWORD the admin role
that creates databases and extensions. The historical localhost fallback is
preserved for local runs. In the CI service image the bootstrap role
(corpus_user) IS the superuser, so both roles resolve to it there.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncpg

_PG_HOST = os.environ.get("POSTGRES_HOST", "localhost")
_PG_PORT = os.environ.get("POSTGRES_PORT", "5432")
_PG_USER = os.environ.get("POSTGRES_USER", "corpus_user")
_PG_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "corpus_pass")
_SUPERUSER = os.environ.get("POSTGRES_SUPERUSER", "postgres")
_SUPERUSER_PASSWORD = os.environ.get("POSTGRES_SUPERUSER_PASSWORD", "postgres")

BASE_DSN = f"postgresql://{_PG_USER}:{_PG_PASSWORD}@{_PG_HOST}:{_PG_PORT}"
# Per-process by default: concurrent pytest sessions used to share ONE fixed
# name, and a session's create/teardown force-drop removed the other's
# database mid-run (issue #327). The pid suffix gives every session its own
# throwaway database; set CORPUS_KB_TEST_DB to pin one shared name on purpose.
DB_NAME = os.environ.get("CORPUS_KB_TEST_DB") or f"corpus_kb_t11_{os.getpid() % 100000}_test"
DSN = f"{BASE_DSN}/{DB_NAME}"
TEST_TENANT = "00000000-0000-0000-0000-000000000002"

#: Cluster-wide NON-superuser role for RLS-negative assertions. The app role
#: is a plain role locally but the bootstrap SUPERUSER in the CI service
#: image, and a superuser bypasses row level security entirely — a negative
#: "RLS blocks this read" assertion through the app pool lies there. Tests
#: read through SET ROLE to this NOLOGIN role instead; the membership grant
#: (harmless for a superuser, required locally) and the per-database table
#: grants happen in :func:`create_research_db`.
RLS_PROBE_ROLE = "corpus_rls_probe"


def super_dsn_for(db_name: str) -> str:
    """The superuser DSN retargeted at ``db_name``.

    Admin connections (create/drop database, extension setup in a scratch
    database) must name the database EXPLICITLY: asyncpg defaults a DSN
    without one to the USER name, which only works on hosts where a
    database named after the role exists. The ``postgres`` maintenance
    database is the repo's admin convention (setup_steps.py and the
    scratch harnesses connect there; the official image always has it).
    """
    return f"postgresql://{_SUPERUSER}:{_SUPERUSER_PASSWORD}@{_PG_HOST}:{_PG_PORT}/{db_name}"


SUPER_DSN = super_dsn_for("postgres")


async def ensure_rls_probe(conn: asyncpg.Connection) -> None:
    """Create the cluster-wide RLS probe role once, then grant it to the app role.

    Any admin (superuser) connection may call this; the role creation is
    idempotent and the membership grant is what lets a plain app role SET
    ROLE to the probe (a superuser may SET ROLE to any role regardless).
    """
    await conn.execute(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{RLS_PROBE_ROLE}') "
        f"THEN CREATE ROLE {RLS_PROBE_ROLE} NOLOGIN; END IF; END $$"
    )
    statements = {"grant": f"GRANT {RLS_PROBE_ROLE} TO {_PG_USER}"}
    await conn.execute(statements["grant"])


# DDL identifiers cannot be bound; guard the constants instead.
if not re.fullmatch(r"[a-z_0-9]+", DB_NAME):
    raise ValueError(f"DB_NAME must be a bare identifier, got {DB_NAME!r}")
if not re.fullmatch(r"[a-z_0-9]+", _PG_USER):
    raise ValueError(f"POSTGRES_USER must be a bare identifier, got {_PG_USER!r}")


async def create_research_db() -> str:
    import asyncpg

    admin = await asyncpg.connect(SUPER_DSN)
    admin_statements = {
        "drop": f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)',
        "create": f'CREATE DATABASE "{DB_NAME}" OWNER {_PG_USER}',
    }
    await admin.execute(admin_statements["drop"])
    await admin.execute(admin_statements["create"])
    await admin.close()

    # Extension setup connects to the SCRATCH database as the superuser (the
    # pre-portability behavior: locally corpus_user is not a superuser; in
    # the CI service image both roles resolve to the bootstrap superuser).
    # DB_NAME is read at call time so monkeypatched scratch names keep working.
    superconn = await asyncpg.connect(super_dsn_for(DB_NAME))
    await superconn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    await superconn.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
    # Cluster-level RLS probe role (see RLS_PROBE_ROLE): create once, grant
    # the app role membership so tests can SET ROLE to it.
    await ensure_rls_probe(superconn)
    await superconn.close()

    # The halfvec(2560) schema (migration 025 regime) carries only LEGAL
    # indexes (halfvec caps at 4000 dims), so the file executes verbatim.
    # Extension-gated 004/005 are skipped with a loud warning by the shared
    # bootstrap; applied names are recorded in corpus.schema_migrations.
    from corpus_kb._setup.schema_apply import apply_schema

    await apply_schema(DSN)

    # Grants for the RLS probe role, applied by the table owner after the
    # schema exists. RLS still applies to the probe (non-owner, non-superuser),
    # so a cross-tenant read through it legitimately returns zero rows.
    conn = await asyncpg.connect(DSN)
    try:
        statements = {"grant_usage": f"GRANT USAGE ON SCHEMA public, corpus TO {RLS_PROBE_ROLE}"}
        await conn.execute(statements["grant_usage"])
        await conn.execute(
            f"GRANT SELECT ON ALL TABLES IN SCHEMA public, corpus TO {RLS_PROBE_ROLE}"
        )
    finally:
        await conn.close()
    return DSN


async def drop_research_db() -> None:
    import asyncpg

    admin = await asyncpg.connect(SUPER_DSN)
    statements = {"drop": f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)'}
    await admin.execute(statements["drop"])
    await admin.close()


async def superuser_conn() -> asyncpg.Connection:
    """BYPASSRLS connection for infrastructure verification reads.

    Opens the SUPERUSER DSN, not the app-role DSN. The old app-role connect
    only bypassed RLS where the bootstrap role is a superuser (the CI service
    image). On a plain local server corpus_user is a normal role, and every
    tenant table is FORCE RLS (migration 011), so the owner itself sees zero
    rows without the tenant GUC: infrastructure reads returned None and
    cleanup DELETEs silently matched nothing. The scratch database can only
    exist because :func:`create_research_db` already connects through this
    same superuser DSN, so it works wherever the harness works.
    """
    import asyncpg

    return await asyncpg.connect(super_dsn_for(DB_NAME))


def set_env(dsn: str) -> None:
    os.environ["CORPUS_KB_DATABASE_URL"] = dsn
    os.environ["CORPUS_KB_SNAPSHOT_PERIOD"] = "2"


def unset_env() -> None:
    os.environ.pop("CORPUS_KB_DATABASE_URL", None)
    os.environ.pop("CORPUS_KB_SNAPSHOT_PERIOD", None)


async def reset_singletons() -> None:
    from corpus_kb.domain.application import reset_app
    from corpus_kb.handlers.research_handler import reset_research_handler

    reset_app()
    reset_research_handler()


if __name__ == "__main__":
    # One-line bootstrap for the demo/e2e recipes (docs/research/UI-DEMO.md):
    # create the scratch database and print its application DSN.
    print(asyncio.run(create_research_db()))
