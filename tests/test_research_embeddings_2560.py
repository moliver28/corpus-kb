"""Tests for SYNC-09: parallel 2560-dim research vectors (D5, #733 item 3).

Covers:
  * migrations + rollbacks on both DuckDB (056) and Postgres (055);
  * default config lockstep (research.embedder.dimensions == 2560);
  * ResearchEmbedder 2560 emit, cache hit, config override to 1024, 1024
    non-padding fallback, and sub-1024 abstention;
  * dual-write of embedding_2560 + 1024-d MRL slice into research_units and
    research_exchanges (dimensions == 2560);
  * promotion guard accepting 2560 and 1024 while halting other widths;
  * end-to-end research retrieval on the 2560 plane plus legacy 1024 fallback.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import duckdb
import pytest

from corpus_kb._setup.migrate import run_migrations
from corpus_kb._setup.schema_apply import apply_schema
from corpus_kb.config import get_default_config, load_config
from corpus_kb.projections.research._embed import (
    RESEARCH_DIMENSIONS,
    RESEARCH_DIMENSIONS_2560,
    ResearchEmbedder,
)
from corpus_kb.projections.research._embed_writes import (
    apply_unit_embeddings,
    embed_exchange_texts,
)
from corpus_kb.rag.embedder import FakeEmbedder
from corpus_kb.research.conn import tenant_scope
from corpus_kb.research.promotion import (
    ALLOWED_PROMOTABLE_DIMENSIONS,
    PROMOTABLE_DIMENSIONS,
    NonPromotableDimensionsError,
    assert_promotable,
)
from corpus_kb.research.retrieval import ResearchQuery, research_search
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

TENANT = "00000000-0000-0000-0000-000000000001"
PROJECT = "11111111-1111-1111-1111-111111111111"
MIGRATIONS_PG = Path("src/corpus_kb/migrations")
MIGRATIONS_DUCK = Path("src/corpus_kb/migrations_duckdb")


class _CountingFake(FakeEmbedder):
    def __init__(self, dims: int) -> None:
        super().__init__({"embedding": {"dimensions": dims}})
        self.calls = 0

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return super().embed_batch(texts)


def test_default_config_sets_research_embedder_2560() -> None:
    defaults = get_default_config()
    research: Any = defaults["research"]
    assert research["embedder"]["dimensions"] == 2560
    loaded = load_config()
    loaded_research: Any = loaded["research"]
    assert loaded_research["embedder"]["dimensions"] == 2560


def test_promotion_guard_accepts_2560_and_1024_only() -> None:
    assert PROMOTABLE_DIMENSIONS == 2560
    assert set(ALLOWED_PROMOTABLE_DIMENSIONS) == {1024, 2560}
    assert_promotable(2560)
    assert_promotable(1024)
    for bad in (256, 768, 1536, 4096):
        with pytest.raises(NonPromotableDimensionsError, match="halt"):
            assert_promotable(bad)


async def test_duckdb_migration_056_apply_and_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "m056.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db_path))

    con = duckdb.connect(str(db_path))
    try:
        for table in ("research_units", "research_exchanges", "embedding_cache"):
            cols = {
                r[0]: r[1]
                for r in con.execute(
                    "SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = ?",
                    [table],
                ).fetchall()
            }
            assert cols["embedding"] == "FLOAT[1024]"
            assert cols["embedding_2560"] == "FLOAT[2560]"

        rollback_sql = (MIGRATIONS_DUCK / "rollback_056_research_embeddings_2560.sql").read_text(
            encoding="utf-8"
        )
        for stmt in rollback_sql.split(";"):
            clean = "\n".join(ln for ln in stmt.splitlines() if not ln.strip().startswith("--"))
            if clean.strip():
                con.execute(clean)

        for table in ("research_exchanges", "embedding_cache"):
            cols = {
                r[0]: r[1]
                for r in con.execute(
                    "SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = ?",
                    [table],
                ).fetchall()
            }
            assert cols["embedding"] == "FLOAT[1024]"
            assert "embedding_2560" not in cols
        unit_cols = {
            r[0]: r[1]
            for r in con.execute(
                "SELECT column_name, data_type FROM duckdb_columns()"
                " WHERE table_name = 'research_units'",
            ).fetchall()
        }
        assert unit_cols["embedding"] == "FLOAT[1024]"
        assert con.execute(
            "SELECT count(*) FROM research_units WHERE embedding_2560 IS NOT NULL"
        ).fetchone() == (0,)
    finally:
        con.close()


async def test_duckdb_2560_embed_dual_write_cache_and_retrieval(tmp_path: Path) -> None:
    db_path = tmp_path / "sync09.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db_path))
    gateway = await DuckDbGateway.connect(str(db_path))
    try:
        doc_id = str(uuid4())
        text_a = "Customers need faster onboarding tutorials and guided checklists."
        text_b = "Quarterly warehouse inventory reconciliation took four days."
        sha_a = hashlib.sha256(text_a.encode()).hexdigest()
        sha_b = hashlib.sha256(text_b.encode()).hexdigest()

        await gateway.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id, title)"
            " VALUES ($1, $2, 'sync09://doc', 'interview', $3, 'Onboarding')",
            doc_id,
            TENANT,
            PROJECT,
        )
        for uid, seq, text, sha in ((1, 1, text_a, sha_a), (2, 2, text_b, sha_b)):
            await gateway.execute(
                "INSERT INTO research_units"
                " (unit_id, tenant_id, doc_id, seq, text, text_sha256, role_in_exchange)"
                " VALUES ($1, $2, $3, $4, $5, $6, 'answer')",
                uid,
                TENANT,
                doc_id,
                seq,
                text,
                sha,
            )
        await gateway.execute(
            "INSERT INTO research_exchanges"
            " (exchange_id, tenant_id, doc_id, seq, q_unit_ids, a_unit_ids,"
            " question_text, qa_text)"
            " VALUES (10, $1, $2, 1, [1], [1], 'How was onboarding?', $3)",
            TENANT,
            doc_id,
            f"Q: How was onboarding?\nA: {text_a}",
        )
        await gateway.execute(
            "UPDATE research_units SET exchange_id = 10 WHERE unit_id = 1 AND tenant_id = $1",
            TENANT,
        )

        fake_2560 = _CountingFake(2560)
        embedder = ResearchEmbedder(None, fake_2560, gateway=gateway)
        assert embedder.target_dimensions == RESEARCH_DIMENSIONS_2560
        assert embedder.model_revision == "2560"

        await apply_unit_embeddings(
            gateway, embedder, TENANT, doc_id, {sha_a: text_a, sha_b: text_b}
        )
        written = await embed_exchange_texts(
            gateway, embedder, TENANT, doc_id, {10: f"Q: How was onboarding?\nA: {text_a}"}
        )
        assert written == 1

        row = await gateway.fetchrow(
            "SELECT dimensions, model_revision, len(embedding) AS d1024,"
            " len(embedding_2560) AS d2560, len(embedding_256) AS d256"
            " FROM research_units WHERE tenant_id = $1 AND unit_id = 1",
            TENANT,
        )
        assert row is not None
        assert row["dimensions"] == 2560
        assert row["model_revision"] == "2560"
        assert row["d1024"] == 1024
        assert row["d2560"] == 2560
        assert row["d256"] == 256

        # Cache hit: zero additional embedder calls on replay.
        calls_before = fake_2560.calls
        again = await embedder.embed_cached(TENANT, text_a)
        assert again is not None and len(again) == 2560
        assert fake_2560.calls == calls_before

        # End-to-end retrieval arm on the 2560 plane.
        hits = await research_search(
            gateway,
            embedder,
            ResearchQuery(
                query="faster onboarding tutorials",
                tenant_id=UUID(TENANT),
                project_id=UUID(PROJECT),
                k=5,
                rerank=False,
            ),
        )
        assert hits
        assert any("onboarding" in c.answer_text.lower() for c in hits)

        # Explicit 1024 override emits 1024 (honors research.embedder.dimensions).
        emb_1024 = ResearchEmbedder(
            None, _CountingFake(2560), gateway=gateway, target_dimensions=RESEARCH_DIMENSIONS
        )
        vec_1024 = await emb_1024.embed_cached(TENANT, "explicit 1024 slice")
        assert vec_1024 is not None and len(vec_1024) == 1024

        # Legacy 1024-only model never pads to 2560; sub-1024 abstains.
        emb_legacy = ResearchEmbedder(None, _CountingFake(1024), gateway=gateway)
        vec_legacy = await emb_legacy.embed_cached(TENANT, "legacy 1024 model")
        assert vec_legacy is not None and len(vec_legacy) == 1024

        emb_small = ResearchEmbedder(None, _CountingFake(768), gateway=gateway)
        assert await emb_small.embed_cached(TENANT, "too small model") is None
    finally:
        await gateway.close()


async def test_duckdb_2560_query_reads_legacy_1024_only_rows(tmp_path: Path) -> None:
    """Parallel D5 guarantee: 1024-only rows stay readable by a 2560 embedder."""
    db_path = tmp_path / "legacy1024.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db_path))
    gateway = await DuckDbGateway.connect(str(db_path))
    try:
        doc_id = str(uuid4())
        text = "Legacy transcript row embedded only at 1024 dims."
        sha = hashlib.sha256(text.encode()).hexdigest()
        await gateway.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id, title)"
            " VALUES ($1, $2, 'sync09://legacy', 'interview', $3, 'Legacy')",
            doc_id,
            TENANT,
            PROJECT,
        )
        await gateway.execute(
            "INSERT INTO research_units"
            " (unit_id, tenant_id, doc_id, seq, text, text_sha256, role_in_exchange)"
            " VALUES (1, $1, $2, 1, $3, $4, 'answer')",
            TENANT,
            doc_id,
            text,
            sha,
        )
        legacy_emb = ResearchEmbedder(None, _CountingFake(1024), gateway=gateway)
        await apply_unit_embeddings(gateway, legacy_emb, TENANT, doc_id, {sha: text})

        row = await gateway.fetchrow(
            "SELECT dimensions, embedding_2560 FROM research_units WHERE unit_id = 1"
        )
        assert row is not None
        assert row["dimensions"] == 1024
        assert row["embedding_2560"] is None

        emb_2560 = ResearchEmbedder(None, _CountingFake(2560), gateway=gateway)
        hits = await research_search(
            gateway,
            emb_2560,
            ResearchQuery(
                query="Legacy transcript row",
                tenant_id=UUID(TENANT),
                project_id=UUID(PROJECT),
                k=5,
                rerank=False,
            ),
        )
        assert hits
        assert any("Legacy transcript" in c.answer_text for c in hits)
    finally:
        await gateway.close()


def _pg_column_sql() -> str:
    """Namespace-qualified column probe: no regclass, no search_path dependence."""
    return """
        SELECT format_type(a.atttypid, a.atttypmod) AS typ
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = $1
          AND a.attname = $2 AND NOT a.attisdropped
        """


async def _pg_column_typ(conn: Any, table: str, column: str) -> tuple[Any, str, str]:
    """Column type, table-presence flag, and the applied-migration tail."""
    row = await conn.fetchrow(_pg_column_sql(), table, column)
    table_row = await conn.fetchrow(
        "SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tablename = $1",
        table,
    )
    migration_rows = await conn.fetch(
        "SELECT filename FROM corpus.schema_migrations ORDER BY filename DESC LIMIT 3"
    )
    tail = ",".join(str(r["filename"]) for r in migration_rows)
    return row, "present" if table_row is not None else "missing", tail


async def _own_database() -> str:
    """Create a unique throwaway Postgres DB with vector + uuid-ossp.

    Order independence by construction: nothing else touches this DB, so
    no shared-fixture lifecycle can interfere with the assertions. The
    admin pattern mirrors tests/research_db.create_research_db (env-derived
    DSN, so the CI service container and a local compose stack both work).
    """
    import asyncpg
    import research_db

    db_name = f"corpus_kb_sync09_{os.getpid() % 100000}_{uuid4().hex[:8]}"
    admin = await asyncpg.connect(research_db.SUPER_DSN)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{db_name}" OWNER {research_db._PG_USER}')
    finally:
        await admin.close()
    superconn = await asyncpg.connect(research_db.super_dsn_for(db_name))
    try:
        await superconn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await superconn.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
    finally:
        await superconn.close()
    return f"{research_db.BASE_DSN}/{db_name}"


async def _drop_database(dsn: str) -> None:
    """Drop a throwaway DB by DSN (the last path segment is the name)."""
    import asyncpg
    import research_db

    db_name = dsn.rsplit("/", 1)[1]
    if not re.fullmatch(r"[a-z_0-9]+", db_name):
        raise ValueError(f"scratch database name must be a bare identifier: {db_name!r}")
    admin = await asyncpg.connect(research_db.SUPER_DSN)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.mark.requires_postgres
async def test_postgres_migration_055_apply_rollback_and_2560_retrieval() -> None:
    """Postgres proof: 055 columns + 2560 insert/read/retrieval + rollback round-trip.

    The test OWNS its database (unique throwaway, migrated to head by the
    runner itself), so no shared-fixture lifecycle can interfere with any
    assertion: apply -> 2560 dual-write insert/read -> retrieval ->
    rollback drops the columns -> re-apply restores them.
    """
    import asyncpg
    import research_db

    try:
        probe = await asyncpg.connect(research_db.SUPER_DSN, timeout=5)
        await probe.close()
    except Exception as exc:
        pytest.skip(
            f"Postgres admin role unreachable ({type(exc).__name__}). Set "
            "POSTGRES_SUPERUSER, POSTGRES_SUPERUSER_PASSWORD, and "
            "CORPUS_KB_DATABASE_URL for your server. "
            "See docs/DEVELOPMENT.md, section 'Local test database'."
        )

    dsn = await _own_database()
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    try:
        # The shared bootstrap (storage/schema.sql + every numbered
        # migration): run_migrations alone assumes the base schema exists.
        await apply_schema(dsn)

        async with tenant_scope(pool, TENANT) as conn:
            for table in ("research_units", "research_exchanges", "embedding_cache"):
                row, table_state, migration_tail = await _pg_column_typ(
                    conn, table, "embedding_2560"
                )
                assert row is not None and row["typ"] == "halfvec(2560)", (
                    f"{table}: row={row} table={table_state} migration_tail=[{migration_tail}]"
                )

        doc_id = str(uuid4())
        project_id = str(uuid4())
        text = "Postgres research unit embedded natively at 2560 dimensions."
        sha = hashlib.sha256(text.encode()).hexdigest()

        async with tenant_scope(pool, TENANT) as conn:
            await conn.execute(
                "INSERT INTO research_projects (project_id, tenant_id, name, slug)"
                " VALUES ($1, $2, 'Sync09 PG', $3)",
                project_id,
                TENANT,
                f"sync09-{project_id[:8]}",
            )
            await conn.execute(
                "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id, title)"
                " VALUES ($1, $2, 'sync09://pg', 'interview', $3, 'PG 2560')",
                doc_id,
                TENANT,
                project_id,
            )
            await conn.execute(
                "INSERT INTO research_units"
                " (tenant_id, doc_id, seq, text, text_sha256, role_in_exchange)"
                " VALUES ($1, $2, 1, $3, $4, 'answer')",
                TENANT,
                doc_id,
                text,
                sha,
            )

        fake_2560 = _CountingFake(2560)
        embedder = ResearchEmbedder(pool, fake_2560)
        await apply_unit_embeddings(pool, embedder, TENANT, doc_id, {sha: text})

        async with tenant_scope(pool, TENANT) as conn:
            row = await conn.fetchrow(
                "SELECT dimensions, model_revision, embedding IS NOT NULL AS has_1024,"
                " embedding_2560 IS NOT NULL AS has_2560"
                " FROM research_units WHERE tenant_id = $1 AND doc_id = $2",
                TENANT,
                doc_id,
            )
            assert row is not None
            assert row["dimensions"] == 2560
            assert row["model_revision"] == "2560"
            assert row["has_1024"] is True
            assert row["has_2560"] is True

        hits = await research_search(
            pool,
            embedder,
            ResearchQuery(
                query="embedded natively at 2560 dimensions",
                tenant_id=UUID(TENANT),
                project_id=UUID(project_id),
                k=5,
                rerank=False,
            ),
        )
        assert hits
        assert any("2560 dimensions" in c.answer_text for c in hits)

        # Verify rollback_055 cleanly drops embedding_2560, then re-apply 055.
        rollback_sql = (MIGRATIONS_PG / "rollback_055_research_embeddings_2560.sql").read_text(
            encoding="utf-8"
        )
        forward_sql = (MIGRATIONS_PG / "055_research_embeddings_2560.sql").read_text(
            encoding="utf-8"
        )
        async with pool.acquire() as conn:
            try:
                await conn.execute(rollback_sql)
                for table in ("research_units", "research_exchanges", "embedding_cache"):
                    row = await conn.fetchrow(_pg_column_sql(), table, "embedding_2560")
                    assert row is None, f"{table}.embedding_2560 survived rollback"
            finally:
                await conn.execute(forward_sql)
    finally:
        await pool.close()
        await _drop_database(dsn)
