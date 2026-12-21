"""``retrieval.multi_query`` against the REAL DuckDB backend (issue #136).

The unit file (test_multi_query.py) pins fan-out/fusion over a fake
backend; nothing exercised the legs against a migrated mirror schema.
This file runs the full QueryHandler search on a tmp .duckdb with the
embedder stubbed hermetically and ONLY the rewriter's LLM edge patched,
so the real arms, RRF fusion, and envelope wiring run end to end:

- flag off: one backend pass, no ``query_rewrites`` key;
- flag on: one real arm run per rewrite, fused, ``query_rewrites``
  present, and byte-identical across two runs (rule 9);
- a rewriter that answers nothing degrades to the single-query path
  with the honest note in ``degraded_excluded.reasons``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from corpus_kb.contracts.envelopes import SEARCH_ENVELOPE
from corpus_kb.handlers.query_handler import QueryHandler
from corpus_kb.handlers.query_integrity import envelope_to_payload
from corpus_kb.handlers.query_rewrites import QueryRewriter
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway

pytest.importorskip("duckdb")

TENANT = "a0000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"
C_HOUSING = "c0000000-0000-0000-0000-000000000001"
C_RENT = "c0000000-0000-0000-0000-000000000002"
C_SLOTH = "c0000000-0000-0000-0000-000000000003"

REWRITES = ["rent trends"]


def _bucket(token: str, dims: int = 2560) -> int:
    return sum(ord(ch) for ch in token) % dims


def _one_hot(token: str, dims: int = 2560) -> list[float]:
    vec = [0.0] * dims
    vec[_bucket(token, dims)] = 1.0
    return vec


class StubEmbedder:
    """Deterministic hash bag-of-words embedder (test_duckdb_search shape)."""

    def __init__(self, dims: int = 2560) -> None:
        self.dims = dims

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        for token in text.lower().split():
            vec[_bucket(token, self.dims)] += 1.0
        return vec


async def _seeded_gateway(tmp_path: Path) -> DuckDbGateway:
    from corpus_kb._setup.migrate import run_duckdb_migrations

    db = tmp_path / "multi_query.duckdb"
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        DOC,
        TENANT,
        "seed.md",
        "text",
        "hash-seed",
    )
    rows = [
        (C_HOUSING, 0, "housing crisis", _one_hot("housing")),
        (C_RENT, 1, "rent trends", _one_hot("rent")),
        (C_SLOTH, 2, "quick sloth", _one_hot("zzalien")),
    ]
    for cid, index, text, emb in rows:
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            cid,
            TENANT,
            DOC,
            index,
            text,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), FALSE)",
            cid,
            TENANT,
            "stub",
            emb,
        )
    return gateway


def _config(multi_enabled: bool) -> dict[str, Any]:
    return {
        "embedding": {"provider": "ollama"},
        "retrieval": {
            "exclude_degraded": True,
            "expand_to_parent": False,
            "multi_query": {
                "enabled": multi_enabled,
                "variants": 3,
                "model": "qwen3:4b",
                "base_url": "http://localhost:11434",
                "timeout_seconds": 8,
            },
        },
        "reranking": {"enabled": False},
    }


@pytest.fixture
async def gw(tmp_path: Path):
    gateway = await _seeded_gateway(tmp_path)
    try:
        yield gateway
    finally:
        await gateway.close()


def _handler(gateway: DuckDbGateway, multi_enabled: bool) -> QueryHandler:
    return QueryHandler(
        gateway,
        embedder=StubEmbedder(),
        config=_config(multi_enabled),
    )


def _canned_rewrites(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch ONLY the LLM edge: the wiring, fan-out and fusion stay real."""

    def canned(self: QueryRewriter, query: str) -> list[str]:
        return list(REWRITES)

    monkeypatch.setattr(QueryRewriter, "rewrites", canned)


async def test_flag_off_is_single_query_without_rewrites_key(
    gw: DuckDbGateway,
) -> None:
    """OFF: the single-query path; the envelope stays at its base key-set."""
    from corpus_kb.domain.models import SearchQuery

    handler = _handler(gw, multi_enabled=False)
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=UUID(TENANT), k=5)
    )
    payload = envelope_to_payload(envelope)
    assert "query_rewrites" not in payload
    assert set(payload) == set(SEARCH_ENVELOPE)
    ids = [str(r.chunk_id) for r in envelope.results]
    assert C_HOUSING in ids and C_SLOTH in ids


async def test_flag_on_fans_out_over_the_real_backend_and_fuses(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ON: the rewrite leg runs the REAL arms; the fused list is stable."""
    from corpus_kb.domain.models import SearchQuery

    _canned_rewrites(monkeypatch)
    handler = _handler(gw, multi_enabled=True)
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=UUID(TENANT), k=5)
    )
    payload = envelope_to_payload(envelope)
    assert payload["query_rewrites"] == REWRITES
    ids = [str(r.chunk_id) for r in envelope.results]
    # Both legs' rank-1 hits reach the fused list; one-hot embeddings tie
    # the two at 1/(rrf_k+1), so the chunk-id order decides.
    assert set(ids) >= {C_HOUSING, C_RENT}
    assert ids == sorted(ids, key=UUID)
    again = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=UUID(TENANT), k=5)
    )
    assert envelope_to_payload(again)["result"] == payload["result"]


async def test_unusable_rewrites_degrade_to_single_query_with_the_note(
    gw: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewriter answering nothing keeps the single-query path + note."""
    from corpus_kb.domain.models import SearchQuery
    from corpus_kb.handlers.query_integrity import REASON_MULTI_QUERY_UNAVAILABLE

    monkeypatch.setattr(QueryRewriter, "rewrites", lambda self, query: [])
    handler = _handler(gw, multi_enabled=True)
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=UUID(TENANT), k=5)
    )
    payload = envelope_to_payload(envelope)
    assert "query_rewrites" not in payload
    assert REASON_MULTI_QUERY_UNAVAILABLE in payload["degraded_excluded"]["reasons"]
    ids = [str(r.chunk_id) for r in envelope.results]
    assert C_HOUSING in ids
