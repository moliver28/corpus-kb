"""SYNC-05 unit and ingest tests: scope registry, shared resolver, and lens SQL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.contracts import OPERATIONS
from corpus_kb.errors import ValidationError
from corpus_kb.master.state_store import project_id_for_slug
from corpus_kb.rag.self_query import Predicate, build_filter_sql, project_lens_exists_sql
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.tools.ingest_tools import ingest_directory, ingest_file
from corpus_kb.tools.project_tools import project_provision
from corpus_kb.tools.scope_tools import (
    normalize_scope,
    resolve_ingest_project_id,
    resolve_scope_project_id,
)
from corpus_kb.utils.models import Chunk

TENANT = "00000000-0000-0000-0000-000000000001"
SCOPED_OPS = frozenset(
    {"search", "search_context", "search_similar", "ask", "ingest_file", "ingest_directory"}
)
UNTOUCHED_OPS = frozenset({"events_summary", "list_documents", "coding_pool", "ingest_reembed"})


async def _migrated(tmp_path: Path, name: str) -> tuple[Path, DuckDbGateway]:
    path = tmp_path / name
    await run_migrations(duckdb_path_to_conn_string(path))
    return path, await DuckDbGateway.connect(str(path))


def _cleanup(path: Path) -> None:
    for suffix in ("", ".wal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _stub_embed_extract(monkeypatch: pytest.MonkeyPatch, vec: list[float] | None = None) -> None:
    from corpus_kb.extraction import ExtractStats

    embedding = vec if vec is not None else [1.0] + [0.0] * 2559

    async def fake_embed(
        chunks: list[Chunk], config: dict[str, Any], **kwargs: Any
    ) -> tuple[bool, None]:
        for chunk in chunks:
            chunk.embedding = list(embedding)
        return False, None

    async def fake_extract(
        *args: Any, **kwargs: Any
    ) -> tuple[list[Any], list[Any], str, ExtractStats]:
        return (
            [],
            [],
            "stub",
            ExtractStats(
                backend="stub",
                requested_entities=0,
                kept_entities=0,
                requested_relations=0,
                kept_relations=0,
            ),
        )

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)


def test_catalogue_declares_scope_only_on_derived_plugin_ops() -> None:
    by_name = {op.name: {p.name for p in op.params} for op in OPERATIONS}
    for name in SCOPED_OPS:
        assert "scope" in by_name[name], f"{name} must declare scope"
    for name in UNTOUCHED_OPS:
        assert "scope" not in by_name[name], f"{name} must stay untouched"


def test_normalize_scope_handles_absent_all_and_invalid() -> None:
    assert normalize_scope(None) is None
    assert normalize_scope("") is None
    assert normalize_scope("   ") is None
    assert normalize_scope("all") is None
    assert normalize_scope(" alpha ") == "alpha"
    with pytest.raises(ValidationError):
        normalize_scope(123)


def test_project_lens_exists_sql_reuses_claims_join() -> None:
    default_sql = project_lens_exists_sql(4)
    frag, params = build_filter_sql([Predicate(target="project", op="=", value="pid-1")], 4)
    assert frag == f" AND {default_sql}"
    assert params == ["pid-1"]
    custom_sql = project_lens_exists_sql(5, "c_scope.doc_id")
    assert "lens_docs.doc_id = c_scope.doc_id" in custom_sql
    assert "pc.project_id = $5" in custom_sql


async def test_resolve_scope_project_id_modes(tmp_path: Path) -> None:
    path, gateway = await _migrated(tmp_path, "scope-resolve.duckdb")
    try:
        assert await resolve_scope_project_id(gateway, TENANT, None) is None
        assert await resolve_scope_project_id(gateway, TENANT, "all") is None
        assert await resolve_scope_project_id(gateway, TENANT, "missing", register=False) is None

        alpha_id = await project_id_for_slug(gateway, TENANT, "alpha")
        assert await resolve_scope_project_id(gateway, TENANT, "alpha", register=False) == alpha_id

        # Provisioned raw table shares its deterministic project_id with scope resolution.
        prov = await project_provision(gateway, "gamma", tenant_id=TENANT)
        assert prov["status"] == "success"
        gamma_read = await resolve_scope_project_id(gateway, TENANT, "gamma", register=False)
        assert gamma_read is not None
        gamma_reg = await resolve_scope_project_id(gateway, TENANT, "gamma", register=True)
        assert gamma_reg == gamma_read

        # Unknown slug registers only when register=True.
        delta_id = await resolve_scope_project_id(gateway, TENANT, "delta", register=True)
        assert delta_id is not None
        assert await resolve_scope_project_id(gateway, TENANT, "delta", register=False) == delta_id

        # Caller-set explicit project_id always wins over scope.
        explicit = "99999999-9999-9999-9999-999999999999"
        assert (
            await resolve_ingest_project_id(gateway, TENANT, project_id=explicit, scope="alpha")
            == explicit
        )
        assert await resolve_ingest_project_id(gateway, TENANT, scope=None) is None
        assert await resolve_ingest_project_id(gateway, TENANT, scope="alpha") == alpha_id
    finally:
        await gateway.close()
        _cleanup(path)


async def test_ingest_file_and_directory_scope_and_caller_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed_extract(monkeypatch)
    path, gateway = await _migrated(tmp_path, "scope-ingest.duckdb")
    cfg: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": 2560},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
    }
    doc_a = tmp_path / "alpha_note.txt"
    doc_a.write_text("Alpha project field notes about onboarding friction. " * 4, encoding="utf-8")
    doc_b = tmp_path / "explicit_note.txt"
    doc_b.write_text(
        "Explicit project override content about pricing tiers. " * 4, encoding="utf-8"
    )
    doc_plain = tmp_path / "plain_note.txt"
    doc_plain.write_text(
        "Unscoped pool document about general architecture. " * 4, encoding="utf-8"
    )
    sub_dir = tmp_path / "batch_dir"
    sub_dir.mkdir()
    (sub_dir / "dir_one.txt").write_text(
        "Directory scoped item one about navigation. " * 4, encoding="utf-8"
    )
    (sub_dir / "dir_two.txt").write_text(
        "Directory scoped item two about checkout. " * 4, encoding="utf-8"
    )

    try:
        res_a = await ingest_file(str(doc_a), gateway, config=cfg, tenant_id=TENANT, scope="alpha")
        assert res_a["status"] == "success"
        alpha_id = await resolve_scope_project_id(gateway, TENANT, "alpha", register=False)
        assert alpha_id is not None

        explicit_pid = "88888888-8888-8888-8888-888888888888"
        res_b = await ingest_file(
            str(doc_b),
            gateway,
            config=cfg,
            tenant_id=TENANT,
            project_id=explicit_pid,
            scope="alpha",
        )
        assert res_b["status"] == "success"

        res_plain = await ingest_file(str(doc_plain), gateway, config=cfg, tenant_id=TENANT)
        assert res_plain["status"] == "success"

        res_dir = await ingest_directory(
            str(sub_dir), gateway, config=cfg, tenant_id=TENANT, scope="beta"
        )
        assert res_dir["status"] == "success"
        assert res_dir["total_documents"] == 2
        beta_id = await resolve_scope_project_id(gateway, TENANT, "beta", register=False)
        assert beta_id is not None

        async with gateway.transaction(TENANT) as tx:
            claims_a = await tx.fetch(
                "SELECT doc_id FROM project_claims WHERE tenant_id = $1 AND project_id = $2",
                TENANT,
                alpha_id,
            )
            claims_exp = await tx.fetch(
                "SELECT doc_id FROM project_claims WHERE tenant_id = $1 AND project_id = $2",
                TENANT,
                explicit_pid,
            )
            claims_b = await tx.fetch(
                "SELECT doc_id FROM project_claims WHERE tenant_id = $1 AND project_id = $2",
                TENANT,
                beta_id,
            )
            plain_pid = await tx.fetchval(
                "SELECT project_id FROM documents WHERE tenant_id = $1 AND doc_id = $2",
                TENANT,
                res_plain["document_id"],
            )
        assert [str(r["doc_id"]) for r in claims_a] == [str(res_a["document_id"])]
        assert [str(r["doc_id"]) for r in claims_exp] == [str(res_b["document_id"])]
        assert len(claims_b) == 2
        assert plain_pid is None
    finally:
        await gateway.close()
        _cleanup(path)
