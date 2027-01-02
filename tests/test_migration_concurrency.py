"""Concurrent Postgres migrators converge on one serialized apply.

Regression coverage for RB-05: the migration runner holds a session-level
advisory lock across migrate/apply_schema, re-reads applied names under the
lock, and creates the tracking table race-safely.
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest


def _scratch_dsn(db_name: str) -> tuple[str, str]:
    from tests.research_db import SUPER_DSN

    base = SUPER_DSN.rsplit("/", 1)[0]
    return base, f"{base}/{db_name}"


async def _admin_create(db_name: str) -> None:
    import asyncpg

    from tests.research_db import SUPER_DSN

    admin = await asyncpg.connect(SUPER_DSN)
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await admin.close()


async def _admin_drop(db_name: str) -> None:
    import asyncpg

    from tests.research_db import SUPER_DSN

    admin = await asyncpg.connect(SUPER_DSN)
    try:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            db_name,
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    finally:
        await admin.close()


@pytest.mark.requires_postgres
async def test_n_thread_migrators_converge_without_unique_violation() -> None:
    """Concurrent apply_schema calls serialize and apply each migration once."""
    from corpus_kb._setup.schema_apply import apply_schema

    db_name = f"corpus_kb_migrace_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    _base, dsn = _scratch_dsn(db_name)
    await _admin_create(db_name)
    try:
        workers = 4
        barrier = threading.Barrier(workers)
        errors: list[BaseException] = []

        def _worker() -> list[str]:
            barrier.wait()
            try:
                return asyncio.run(apply_schema(dsn)).applied
            except BaseException as exc:
                errors.append(exc)
                return []

        with ThreadPoolExecutor(max_workers=workers) as pool:
            applied_sets = list(pool.map(lambda _index: _worker(), range(workers)))
        assert errors == []
        applied = [name for applied in applied_sets for name in applied]
        assert applied, "the first migrator must apply the schema"
        assert len(applied) == len(set(applied)), "no migration applied twice"

        import asyncpg

        conn = await asyncpg.connect(dsn)
        try:
            rows = await conn.fetch("SELECT filename FROM corpus.schema_migrations")
        finally:
            await conn.close()
        assert set(applied) == {row["filename"] for row in rows}
    finally:
        await _admin_drop(db_name)


@pytest.mark.requires_postgres
async def test_concurrent_ensure_migrations_table_is_race_safe() -> None:
    """N threads creating the tracking table on a fresh DB all succeed."""
    import asyncpg

    from corpus_kb._setup.migrate_postgres import ensure_migrations_table

    db_name = f"corpus_kb_migtable_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    _base, dsn = _scratch_dsn(db_name)
    await _admin_create(db_name)
    try:
        barrier = threading.Barrier(4)
        errors: list[BaseException] = []

        def _worker() -> None:
            async def _run() -> None:
                conn = await asyncpg.connect(dsn)
                try:
                    barrier.wait()
                    await ensure_migrations_table(conn)
                finally:
                    await conn.close()

            try:
                asyncio.run(_run())
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        conn = await asyncpg.connect(dsn)
        try:
            exists = await conn.fetchval("SELECT to_regclass('corpus.schema_migrations')")
        finally:
            await conn.close()
        assert exists is not None
    finally:
        await _admin_drop(db_name)
