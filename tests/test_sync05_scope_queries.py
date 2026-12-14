"""SYNC-05 query-op and surface tests: search_similar, search_context, ask."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.master.state_store import project_id_for_slug
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools.ask_tools import ask as ask_tool
from corpus_kb.tools.search_tools import search_context, search_similar

TENANT = "00000000-0000-0000-0000-000000000001"
DOC_SEED = "00000000-0000-0000-0000-0000000000a0"
DOC_ALPHA = "00000000-0000-0000-0000-0000000000a1"
DOC_BETA = "00000000-0000-0000-0000-0000000000b1"
CHUNK_SEED = "00000000-0000-0000-0000-0000000001a0"
CHUNK_ALPHA = "00000000-0000-0000-0000-0000000001a1"
CHUNK_ALPHA_CTX = "00000000-0000-0000-0000-0000000001a2"
CHUNK_BETA = "00000000-0000-0000-0000-0000000001b1"


def _unit_vec(a: float, b: float) -> list[float]:
    return [a, b] + [0.0] * 2558


async def _seed_two_projects(tmp_path: Path, name: str) -> tuple[Path, DuckDbGateway]:
    path = tmp_path / name
    await run_migrations(duckdb_path_to_conn_string(path))
    gateway = await DuckDbGateway.connect(str(path))
    alpha_id = await project_id_for_slug(gateway, TENANT, "alpha")
    beta_id = await project_id_for_slug(gateway, TENANT, "beta")
    async with gateway.transaction(TENANT) as tx:
        docs = [
            (DOC_SEED, "alpha_seed.txt", alpha_id),
            (DOC_ALPHA, "alpha_doc.txt", alpha_id),
            (DOC_BETA, "beta_doc.txt", beta_id),
        ]
        for doc_id, source, pid in docs:
            await tx.execute(
                "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
                " VALUES ($1, $2, $3, 'text', $4)",
                doc_id,
                TENANT,
                source,
                pid,
            )
            await tx.execute(
                "INSERT INTO project_claims (tenant_id, project_id, doc_id, source_project_id)"
                " VALUES ($1, $2, $3, $4)",
                TENANT,
                pid,
                doc_id,
                pid,
            )
        chunks = [
            (CHUNK_SEED, DOC_SEED, "zebra calibration seed passage", 0, _unit_vec(1.0, 0.0)),
            (CHUNK_ALPHA, DOC_ALPHA, "zebra calibration alpha finding", 0, _unit_vec(0.8, 0.6)),
            (
                CHUNK_ALPHA_CTX,
                DOC_ALPHA,
                "alpha surrounding follow-up sentence",
                1,
                _unit_vec(0.2, 0.98),
            ),
            # Beta chunk is closer to seed vector (0.99, 0.14) than alpha (0.8, 0.6)!
            (
                CHUNK_BETA,
                DOC_BETA,
                "zebra calibration beta closer finding",
                0,
                _unit_vec(0.99, 0.14),
            ),
        ]
        for chunk_id, doc_id, text, idx, vec in chunks:
            await tx.execute(
                "INSERT INTO chunks (chunk_id, doc_id, tenant_id, text, chunk_index, chunk_type)"
                " VALUES ($1, $2, $3, $4, $5, 'text')",
                chunk_id,
                doc_id,
                TENANT,
                text,
                idx,
            )
            await tx.execute(
                "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding)"
                " VALUES ($1, $2, $3::FLOAT[2560])",
                chunk_id,
                TENANT,
                vector_literal(vec),
            )
    return path, gateway


def _cleanup(path: Path) -> None:
    for suffix in ("", ".wal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _cfg() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": 2560},
        "reranking": {"enabled": False, "backend": None, "return_top_k": 5},
        "retrieval": {"self_query": {"enabled": False}, "exclude_degraded": False},
        "judge": {"enabled": False},
        "master": {"workspace_root": ""},
    }


async def test_search_similar_scope_filters_and_absent_is_noop(tmp_path: Path) -> None:
    path, gateway = await _seed_two_projects(tmp_path, "similar.duckdb")
    try:
        # Scoped to alpha: beta is closer to seed, yet must be excluded!
        scoped = await search_similar(
            gateway, CHUNK_SEED, config=_cfg(), tenant_id=TENANT, k=2, scope="alpha"
        )
        assert scoped["status"] == "success"
        scoped_ids = [str(r["chunk_id"]) for r in scoped["result"]]
        assert CHUNK_ALPHA in scoped_ids
        assert CHUNK_BETA not in scoped_ids

        # Absent scope and scope="all": beta is closest, so beta comes first.
        unscoped = await search_similar(gateway, CHUNK_SEED, config=_cfg(), tenant_id=TENANT, k=2)
        assert unscoped["status"] == "success"
        assert str(unscoped["result"][0]["chunk_id"]) == CHUNK_BETA

        pool_wide = await search_similar(
            gateway, CHUNK_SEED, config=_cfg(), tenant_id=TENANT, k=2, scope="all"
        )
        assert str(pool_wide["result"][0]["chunk_id"]) == CHUNK_BETA

        # Unknown slug degrades to pool-wide like search().
        unknown = await search_similar(
            gateway, CHUNK_SEED, config=_cfg(), tenant_id=TENANT, k=2, scope="no-such-slug"
        )
        assert str(unknown["result"][0]["chunk_id"]) == CHUNK_BETA
    finally:
        await gateway.close()
        _cleanup(path)


async def test_search_context_and_ask_scope_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, gateway = await _seed_two_projects(tmp_path, "context-ask.duckdb")

    class _FakeEmbedder:
        def embed_query(self, text: str) -> list[float]:
            return _unit_vec(1.0, 0.0)

        async def embed_query_async(self, text: str) -> list[float]:
            return _unit_vec(1.0, 0.0)

    monkeypatch.setattr("corpus_kb.rag.create_embedder", lambda cfg, pool=None: _FakeEmbedder())
    monkeypatch.setattr(
        "corpus_kb.handlers.llm_handler.LlmHandler.chat",
        lambda self, *a, **kw: _coro({"error": "stubbed"}),
    )

    try:
        ctx_alpha = await search_context(
            gateway,
            "zebra calibration",
            config=_cfg(),
            tenant_id=TENANT,
            k=5,
            context_chunks=1,
            scope="alpha",
        )
        assert ctx_alpha["status"] == "success"
        alpha_chunks = {str(r["chunk_id"]) for r in ctx_alpha["result"]}
        assert CHUNK_ALPHA in alpha_chunks
        assert CHUNK_BETA not in alpha_chunks

        ctx_all = await search_context(
            gateway,
            "zebra calibration",
            config=_cfg(),
            tenant_id=TENANT,
            k=5,
            context_chunks=1,
            scope="all",
        )
        all_chunks = {str(r["chunk_id"]) for r in ctx_all["result"]}
        assert CHUNK_BETA in all_chunks

        ask_alpha = await ask_tool(
            "zebra calibration",
            config=_cfg(),
            tenant_id=TENANT,
            k=5,
            pg_pool=gateway,
            scope="alpha",
        )
        assert set(ask_alpha) >= {"status", "result", "degraded_excluded"}
        alpha_sources = {str(s["chunk_id"]) for s in ask_alpha["result"]["sources"]}
        assert CHUNK_ALPHA in alpha_sources
        assert CHUNK_BETA not in alpha_sources

        ask_all = await ask_tool(
            "zebra calibration", config=_cfg(), tenant_id=TENANT, k=5, pg_pool=gateway, scope="all"
        )
        all_sources = {str(s["chunk_id"]) for s in ask_all["result"]["sources"]}
        assert CHUNK_BETA in all_sources
    finally:
        await gateway.close()
        _cleanup(path)


async def _coro(value: Any) -> Any:
    return value
