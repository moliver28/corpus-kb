"""Tests for SYNC-04 content-identity side table ``document_content_sha`` (D1).

Verifies:
- Postgres 054 and DuckDB 055 migrations and rollbacks exist and apply/rollback cleanly.
- Standard ingest writes one row per document with SHA-256 of extracted text on both engines.
- Hash-first dedupe via ``documents.file_hash`` stays unchanged.
- Re-ingest of modified content updates ``document_content_sha.content_sha`` in place.
- Delete cascade (DuckDB in-code cascade and Postgres ON DELETE CASCADE) removes the row.
- Cross-engine mirror planning orders ``documents`` before ``document_content_sha`` and copies it.
- ``Document`` aggregate + ``DocumentsProjection`` write ``document_content_sha`` when set.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from corpus_kb._setup.migrate import (
    DUCKDB_DSN_PREFIX,
    duckdb_dsn_to_path,
    run_duckdb_migrations,
    run_migrations,
)
from corpus_kb.domain.aggregates import Document
from corpus_kb.domain.application import CorpusApplication
from corpus_kb.handlers import migrate_data
from corpus_kb.handlers.migrate_attach import fk_insert_order
from corpus_kb.handlers.migrate_digest import corpus_digest
from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.documents_projection import DocumentsProjection
from corpus_kb.projections.event_reader import EventReader
from corpus_kb.storage.duckdb_cascade import delete_document_cascade
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.tools.pipeline.plan import run_pipeline
from corpus_kb.utils.models import Chunk

REPO = Path(__file__).resolve().parents[1]
PG_MIGRATION = REPO / "src" / "corpus_kb" / "migrations" / "054_document_content_sha.sql"
PG_ROLLBACK = REPO / "src" / "corpus_kb" / "migrations" / "rollback_054_document_content_sha.sql"
DUCK_MIGRATION = REPO / "src" / "corpus_kb" / "migrations_duckdb" / "055_document_content_sha.sql"
DUCK_ROLLBACK = (
    REPO / "src" / "corpus_kb" / "migrations_duckdb" / "rollback_055_document_content_sha.sql"
)

TENANT = "00000000-0000-0000-0000-000000000001"
TENANT_UUID = UUID(TENANT)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stub_embed_extract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic embed and extract stubs (no Ollama, no network)."""
    from corpus_kb.extraction import ExtractStats

    async def fake_embed(
        chunks: list[Chunk],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = [0.0] * 2560
        return False, None

    async def fake_extract(
        chunks: list[Chunk],
        ontology: Any,
        source_document_id: str,
        config: dict[str, Any],
        pool: Any = None,
    ) -> tuple[list[Any], list[Any], str, ExtractStats]:
        stats = ExtractStats(
            backend="stub",
            requested_entities=0,
            kept_entities=0,
            requested_relations=0,
            kept_relations=0,
        )
        return [], [], "stub", stats

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


def test_migration_and_rollback_files_exist() -> None:
    """Both engines ship matching forward and rollback SQL files."""
    for path in (PG_MIGRATION, PG_ROLLBACK, DUCK_MIGRATION, DUCK_ROLLBACK):
        assert path.is_file(), f"missing migration file: {path}"


def test_duckdb_migration_apply_rollback_and_reapply(tmp_path: Path) -> None:
    """DuckDB 055 creates document_content_sha, rollback 055 drops it, re-apply restores it."""
    duckdb = pytest.importorskip("duckdb")
    db_path = tmp_path / "sync04.duckdb"
    dsn = f"{DUCKDB_DSN_PREFIX}{db_path.as_posix()}"
    run_duckdb_migrations(dsn)

    con = duckdb.connect(duckdb_dsn_to_path(dsn))
    try:
        cols = {
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'document_content_sha'"
            ).fetchall()
        }
        assert cols == {"doc_id", "tenant_id", "content_sha", "updated_at"}

        con.sql(DUCK_ROLLBACK.read_text(encoding="utf-8"))
        remaining = con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE table_name = 'document_content_sha'"
        ).fetchall()
        assert remaining == []
        # documents table stays intact after rollback.
        doc_tables = con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE table_name = 'documents'"
        ).fetchall()
        assert doc_tables == [("documents",)]

        # Re-apply twice: idempotent.
        sql = DUCK_MIGRATION.read_text(encoding="utf-8")
        con.sql(sql)
        con.sql(sql)
        restored = con.execute("SELECT count(*) FROM document_content_sha").fetchone()
        assert restored == (0,)
    finally:
        con.close()


@pytest.mark.asyncio
async def test_duckdb_ingest_writes_content_sha_and_preserves_dedupe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ingest writes document_content_sha; hash-first dedupe stays unchanged; update refreshes."""
    pytest.importorskip("duckdb")
    _stub_embed_extract(monkeypatch)

    db_path = tmp_path / "ingest-sha.duckdb"
    dsn = f"{DUCKDB_DSN_PREFIX}{db_path.as_posix()}"
    run_duckdb_migrations(dsn)

    config: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": 2560},
        "graph": {"extract_entities": True},
        "ingest": {"contextualize": {"enabled": False}},
    }
    text_v1 = "Extracted document text for content identity test version one. " * 4
    text_v2 = "Updated extracted document text for content identity test version two. " * 4
    path_a = "F:/sync04/doc-a.md"
    path_b = "F:/sync04/doc-b-copy.md"

    gateway = await DuckDbGateway.connect(str(db_path))
    try:
        first = await run_pipeline(text_v1, "text", path_a, config, gateway, TENANT)
        assert first["status"] == "success"
        doc_id = str(first["document_id"])

        row = await gateway.fetchrow(
            "SELECT doc_id, tenant_id, content_sha FROM document_content_sha WHERE doc_id = $1",
            doc_id,
        )
        assert row is not None
        assert row["tenant_id"] == TENANT
        assert row["content_sha"] == _sha256(text_v1)

        # Hash-first dedupe across paths stays unchanged (returns skipped, still 1 row).
        second = await run_pipeline(text_v1, "text", path_b, config, gateway, TENANT)
        assert second["status"] == "skipped"
        assert str(second["document_id"]) == doc_id
        count = await gateway.fetchval("SELECT count(*) FROM document_content_sha")
        assert count == 1

        # Re-ingest modified content at the same path updates content_sha in place.
        third = await run_pipeline(text_v2, "text", path_a, config, gateway, TENANT)
        assert third["status"] == "success"
        assert str(third["document_id"]) == doc_id
        updated = await gateway.fetchrow(
            "SELECT content_sha FROM document_content_sha WHERE doc_id = $1",
            doc_id,
        )
        assert updated is not None
        assert updated["content_sha"] == _sha256(text_v2)

        # Delete cascade removes document_content_sha along with documents.
        deleted = await delete_document_cascade(gateway, TENANT, doc_id)
        assert deleted.get("document_content_sha") == 1
        assert deleted.get("documents") == 1
        after_delete = await gateway.fetchval("SELECT count(*) FROM document_content_sha")
        assert after_delete == 0
    finally:
        await gateway.close()


def test_duckdb_migrate_data_copies_content_sha_in_fk_order(tmp_path: Path) -> None:
    """migrate-data discovers document_content_sha, orders it after documents, and copies it."""
    duckdb = pytest.importorskip("duckdb")
    src_path = tmp_path / "src.duckdb"
    dst_path = tmp_path / "dst.duckdb"
    run_duckdb_migrations(f"{DUCKDB_DSN_PREFIX}{src_path.as_posix()}")
    run_duckdb_migrations(f"{DUCKDB_DSN_PREFIX}{dst_path.as_posix()}")

    doc_id = str(uuid4())
    sha = _sha256("mirrored content body")
    src = duckdb.connect(str(src_path))
    dst = duckdb.connect(str(dst_path))
    try:
        src.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, file_hash) VALUES (?, ?, ?, ?)",
            [doc_id, TENANT, "F:/sync04/mirror.md", sha],
        )
        src.execute(
            "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha) VALUES (?, ?, ?)",
            [doc_id, TENANT, sha],
        )

        plan = migrate_data.build_plan(migrate_data.discover_tables(src))
        by_bare = {entry.name.split(".")[-1]: entry for entry in plan}
        assert by_bare["document_content_sha"].disposition == "copy"

        copies = [entry for entry in plan if entry.disposition == "copy"]
        order = fk_insert_order(dst, [entry.name for entry in copies])
        assert order.index("main.documents") < order.index("main.document_content_sha")

        by_name = {entry.name: entry for entry in copies}
        dst.execute("DELETE FROM tenants")
        for ref in order:
            migrate_data._copy_table(src, dst, by_name[ref], reparse=False)
        migrate_data._verify_counts(src, dst, copies)

        copied = dst.execute(
            "SELECT doc_id, tenant_id, content_sha FROM document_content_sha"
        ).fetchall()
        assert copied == [(doc_id, TENANT, sha)]
        assert corpus_digest(src, copies, transform_text_vectors=False) == corpus_digest(
            dst, copies, transform_text_vectors=False
        )
    finally:
        src.close()
        dst.close()


@pytest.mark.asyncio
async def test_document_aggregate_and_projection_write_content_sha_duckdb(tmp_path: Path) -> None:
    """Document(..., content_sha=...) projects into document_content_sha; None skips it."""
    pytest.importorskip("duckdb")
    db_path = tmp_path / "proj-sha.duckdb"
    run_duckdb_migrations(f"{DUCKDB_DSN_PREFIX}{db_path.as_posix()}")

    gateway = await DuckDbGateway.connect(str(db_path))
    app = CorpusApplication(connection_string=str(tmp_path / "events.db"), backend="duckdb")
    try:
        sha1 = _sha256("projected document content v1")
        sha2 = _sha256("projected document content v2")

        doc_with_sha = Document(
            tenant_id=TENANT_UUID,
            source="proj://with-sha",
            source_type="text",
            file_hash="f" * 64,
            content_sha=sha1,
        )
        doc_legacy = Document(
            tenant_id=TENANT_UUID,
            source="proj://legacy-no-sha",
            source_type="text",
            file_hash="e" * 64,
        )
        app.save(doc_with_sha)
        app.save(doc_legacy)

        docs = DocumentsProjection(
            None, CheckpointManager(gateway=gateway), DLQHandler(gateway=gateway), gateway=gateway
        )
        reader = EventReader(
            None, app.mapper, app.recorder.events_table_name, recorder=app.recorder
        )
        await docs.catch_up(reader, TENANT_UUID)

        row = await gateway.fetchrow(
            "SELECT doc_id, tenant_id, content_sha FROM document_content_sha WHERE doc_id = $1",
            str(doc_with_sha.id),
        )
        assert row is not None
        assert row["tenant_id"] == TENANT
        assert row["content_sha"] == sha1

        legacy_row = await gateway.fetchrow(
            "SELECT content_sha FROM document_content_sha WHERE doc_id = $1",
            str(doc_legacy.id),
        )
        assert legacy_row is None

        # Re-ingesting the same source with a new content_sha updates the surviving doc row.
        doc_updated = Document(
            tenant_id=TENANT_UUID,
            source="proj://with-sha",
            source_type="text",
            file_hash="a" * 64,
            content_sha=sha2,
        )
        app.save(doc_updated)
        await docs.catch_up(reader, TENANT_UUID)

        refreshed = await gateway.fetchrow(
            "SELECT content_sha FROM document_content_sha WHERE doc_id = $1",
            str(doc_with_sha.id),
        )
        assert refreshed is not None
        assert refreshed["content_sha"] == sha2
        total = await gateway.fetchval("SELECT count(*) FROM document_content_sha")
        assert total == 1
    finally:
        await gateway.close()


def _pg_dsn() -> str:
    return os.environ.get(
        "CORPUS_KB_DATABASE_URL",
        "postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb_test",
    )


@pytest.mark.asyncio
async def test_postgres_migration_rollback_and_rls(pg_pool: Any) -> None:
    """Postgres 054 applies, rolls back cleanly, re-applies idempotently, and forces RLS."""
    await run_migrations(_pg_dsn())

    async with pg_pool.acquire() as con:
        try:
            await con.execute(PG_ROLLBACK.read_text(encoding="utf-8"))
            gone = await con.fetchval(
                "SELECT count(*) FROM information_schema.tables"
                " WHERE table_schema = 'public' AND table_name = 'document_content_sha'"
            )
            assert int(gone) == 0
        finally:
            sql = PG_MIGRATION.read_text(encoding="utf-8")
            await con.execute(sql)
            await con.execute(sql)

        flags = await con.fetchrow(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class"
            " WHERE oid = 'public.document_content_sha'::regclass"
        )
        assert flags["relrowsecurity"] is True
        assert flags["relforcerowsecurity"] is True

    doc_id = str(uuid4())
    probe_tenant = "00000000-0000-0000-0000-00000000dead"
    try:
        async with pg_pool.acquire() as con, con.transaction():
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", TENANT)
            await con.execute(
                "INSERT INTO documents (doc_id, tenant_id, source) VALUES ($1::uuid, $2::uuid, $3)",
                doc_id,
                TENANT,
                f"F:/sync04/rls-{doc_id}.md",
            )
            await con.execute(
                "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)"
                " VALUES ($1::uuid, $2::uuid, $3)",
                doc_id,
                TENANT,
                _sha256("rls probe body"),
            )

        async with pg_pool.acquire() as con, con.transaction():
            privileged = await con.fetchval(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            if privileged:
                await con.execute(
                    "DO $$ BEGIN"
                    " IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'corpus_rls_probe')"
                    " THEN CREATE ROLE corpus_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS;"
                    " END IF; END $$;"
                )
                await con.execute("GRANT SELECT ON document_content_sha TO corpus_rls_probe")
                await con.execute("SET ROLE corpus_rls_probe")
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", probe_tenant)
            hidden = await con.fetchval(
                "SELECT count(*) FROM document_content_sha WHERE doc_id = $1::uuid",
                doc_id,
            )
            if privileged:
                await con.execute("RESET ROLE")
            assert hidden == 0
    finally:
        async with pg_pool.acquire() as con, con.transaction():
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", TENANT)
            await con.execute(
                "DELETE FROM documents WHERE tenant_id = $1::uuid AND doc_id = $2::uuid",
                TENANT,
                doc_id,
            )


@pytest.mark.asyncio
async def test_postgres_ingest_writes_content_sha_and_cascades(
    pg_pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres ingest writes content_sha, keeps dedupe unchanged, updates, and cascades."""
    await run_migrations(_pg_dsn())
    _stub_embed_extract(monkeypatch)
    stamp = str(uuid4())
    doc_text = f"Postgres content identity test {stamp} body. " * 4
    config: dict[str, Any] = {
        "graph": {"extract_entities": True},
        "ingest": {"contextualize": {"enabled": False}},
    }
    first = await run_pipeline(
        doc_text, "text", f"F:/sync04/pg-{stamp}-a.md", config, pg_pool, TENANT
    )
    assert first["status"] == "success"
    doc_id = str(first["document_id"])

    try:
        async with pg_pool.acquire() as con, con.transaction():
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", TENANT)
            row = await con.fetchrow(
                "SELECT content_sha FROM document_content_sha WHERE doc_id = $1::uuid",
                doc_id,
            )
            assert row is not None
            assert row["content_sha"] == _sha256(doc_text)

        # Dedupe unchanged: second ingest of same text under another path skips.
        second = await run_pipeline(
            doc_text, "text", f"F:/sync04/pg-{stamp}-b.md", config, pg_pool, TENANT
        )
        assert second["status"] == "skipped"
        assert str(second["document_id"]) == doc_id

        # Re-ingest modified content at the same path updates content_sha in place.
        doc_text_v2 = f"Postgres content identity updated {stamp} body. " * 4
        third = await run_pipeline(
            doc_text_v2, "text", f"F:/sync04/pg-{stamp}-a.md", config, pg_pool, TENANT
        )
        assert third["status"] == "success"
        assert str(third["document_id"]) == doc_id
        async with pg_pool.acquire() as con, con.transaction():
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", TENANT)
            updated = await con.fetchrow(
                "SELECT content_sha FROM document_content_sha WHERE doc_id = $1::uuid",
                doc_id,
            )
            assert updated is not None
            assert updated["content_sha"] == _sha256(doc_text_v2)
    finally:
        # Clean up the test document and verify ON DELETE CASCADE removes the side row.
        async with pg_pool.acquire() as con, con.transaction():
            await con.execute("SELECT set_config('app.current_tenant_id', $1, true)", TENANT)
            await con.execute(
                "DELETE FROM documents WHERE tenant_id = $1::uuid AND doc_id = $2::uuid",
                TENANT,
                doc_id,
            )
            leftover = await con.fetchval(
                "SELECT count(*) FROM document_content_sha WHERE doc_id = $1::uuid",
                doc_id,
            )
            assert leftover == 0
