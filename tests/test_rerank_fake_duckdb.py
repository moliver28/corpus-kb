"""``reranking.enabled`` (backend ``fake``) against the REAL DuckDB backend.

The unit files pin the scorer and the settings; nothing ran a score-based
rerank over candidates fused from the real mirror-schema arms. This file
runs the full QueryHandler search on a tmp .duckdb with hermetic stubs
and ONLY the rerank backend set to the deterministic test double:

- flag off: the fused RRF order (the pipeline's default posture);
- flag on: the fused candidates are re-scored with the ORIGINAL query
  and the order follows the fake scorer exactly (end-to-end proof the
  rerank stage sees the real fused list);
- two enabled runs are byte-identical (rule 9);
- the returned count still honors k (the rerank never grows the list).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from corpus_kb.rag.reranker import FakeReranker
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway

pytest.importorskip("duckdb")

TENANT = "a0000000-0000-0000-0000-000000000001"
DOC = "d0000000-0000-0000-0000-000000000001"
TEXTS = {
    "c0000000-0000-0000-0000-000000000001": "quick brown fox",
    "c0000000-0000-0000-0000-000000000002": "quick sloth",
    "c0000000-0000-0000-0000-000000000003": "quick walrus",
    "c0000000-0000-0000-0000-000000000004": "quick zebra",
}
QUERY = "quick"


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

    db = tmp_path / "rerank.duckdb"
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
    for index, (cid, text) in enumerate(TEXTS.items()):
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
            _one_hot("quick"),
        )
    return gateway


def _config(rerank_enabled: bool, score_floor: float = 0.0) -> dict[str, Any]:
    return {
        "embedding": {"provider": "ollama"},
        "retrieval": {"exclude_degraded": True, "expand_to_parent": False},
        "reranking": {
            "enabled": rerank_enabled,
            "backend": "fake",
            "return_top_k": 5,
            "over_retrieve_n": 60,
            "candidates": 100,
            "score_floor": score_floor,
        },
    }


@pytest.fixture
async def gw(tmp_path: Path):
    gateway = await _seeded_gateway(tmp_path)
    try:
        yield gateway
    finally:
        await gateway.close()


def _handler(
    gateway: DuckDbGateway, rerank_enabled: bool, score_floor: float = 0.0
) -> Any:
    from corpus_kb.handlers.query_handler import QueryHandler

    return QueryHandler(
        gateway,
        embedder=StubEmbedder(),
        config=_config(rerank_enabled, score_floor),
    )


async def _run(
    gateway: DuckDbGateway, rerank_enabled: bool, score_floor: float = 0.0
) -> list[tuple[str, str]]:
    from corpus_kb.domain.models import SearchQuery

    envelope = await _handler(gateway, rerank_enabled, score_floor).handle_search_with_meta(
        SearchQuery(query=QUERY, tenant_id=UUID(TENANT), k=5)
    )
    return [(str(r.chunk_id), r.text) for r in envelope.results]


async def test_flag_off_keeps_the_fused_order(gw: DuckDbGateway) -> None:
    """OFF: the two-arm fusion order, no rerank applied (default posture)."""
    rows = await _run(gw, rerank_enabled=False)
    again = await _run(gw, rerank_enabled=False)
    assert rows == again
    assert {cid for cid, _ in rows} == set(TEXTS)


async def test_flag_on_reranks_the_real_fused_candidates(gw: DuckDbGateway) -> None:
    """ON: the fake scorer re-orders the fused list by its own contract."""
    rows = await _run(gw, rerank_enabled=True)
    fused = await _run(gw, rerank_enabled=False)
    texts_in_fused_order = [text for _, text in fused]
    predicted = FakeReranker().score(QUERY, texts_in_fused_order)
    expected_order = [
        text
        for _, text in sorted(
            zip(predicted, texts_in_fused_order, strict=True), key=lambda p: p[0], reverse=True
        )
    ]
    assert [text for _, text in rows] == expected_order
    again = await _run(gw, rerank_enabled=True)
    assert rows == again, "the fake rerank must be deterministic across runs (rule 9)"
    assert len(rows) == len(fused), "the rerank never grows or shrinks the returned list"


async def test_score_floor_drops_low_scorers(gw: DuckDbGateway) -> None:
    """The default 0.15 floor drops the candidates the fake scores below it."""
    rows = await _run(gw, rerank_enabled=True, score_floor=0.15)
    scores = FakeReranker().score(QUERY, list(TEXTS.values()))
    kept = {text for score, text in zip(scores, TEXTS.values(), strict=True) if score >= 0.15}
    assert {text for _, text in rows} == kept, "the floor must keep exactly the kept scores"
    assert rows, "the floor test must keep at least one row to prove anything"
