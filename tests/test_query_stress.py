"""Adversarial stress on the search/query seams (Wave-3 Lane S, TEST-ONLY).

Hermetic mirror of the test_duckdb_search world: migrated tmp ``.duckdb``
file, QueryHandler over a DuckDbGateway, a deterministic hash embedder, no
Ollama, no Postgres. The boundaries: an empty database, a query far longer
than the corpus, only-emoji and SQL-shaped query strings, top_k at 0 / 1 /
huge / negative, a hybrid answer when the lexical arm returns zero rows,
and the semantic arm in degraded zero-vector mode.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.domain.models import SearchQuery
from corpus_kb.handlers.query_handler import QueryHandler
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.gateway import DuckDbGateway

pytestmark = pytest.mark.asyncio

TENANT1 = "a0000000-0000-0000-0000-000000000001"
DOC1 = "d0000000-0000-0000-0000-000000000001"
C_QUICK = "c0000000-0000-0000-0000-000000000001"  # semantic + lexical for "quick"
C_WALRUS = "c0000000-0000-0000-0000-000000000002"  # semantic only: text lacks "walrus"
C_ZERO = "c0000000-0000-0000-0000-000000000003"  # zero-vector stored row
C_DEAD = "c0000000-0000-0000-0000-000000000004"  # tombstoned

_HANDLER_CONFIG: dict[str, Any] = {
    "embedding": {"provider": "ollama"},
    "retrieval": {"exclude_degraded": True},
    "search": {"reranker": "none"},
    "reranking": {"enabled": False},
}


def _bucket(token: str, dims: int = 2560) -> int:
    return sum(ord(ch) for ch in token) % dims


def _one_hot(token: str, dims: int = 2560) -> list[float]:
    vec = [0.0] * dims
    vec[_bucket(token, dims)] = 1.0
    return vec


class StubEmbedder:
    """Deterministic hash bag-of-words embedder (hermetic Ollama stand-in)."""

    def __init__(self, dims: int = 2560, zero: bool = False) -> None:
        self.dims = dims
        self.zero = zero

    def embed(self, text: str) -> list[float]:
        if self.zero:
            return [0.0] * self.dims
        vec = [0.0] * self.dims
        for token in text.lower().split():
            vec[_bucket(token, self.dims)] += 1.0
        return vec


async def _seed(gateway: DuckDbGateway) -> None:
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, 'seed.md', 'text', 'hash-1')",
        DOC1,
        TENANT1,
    )
    rows: list[tuple[str, str, list[float], bool]] = [
        (C_QUICK, "quick alpha", _one_hot("quick"), False),
        (C_WALRUS, "quick narwhal", _one_hot("walrus"), False),
        (C_ZERO, "quick sloth", [0.0] * 2560, False),
        (C_DEAD, "quick ghost", _one_hot("quick"), True),
    ]
    for i, (cid, text, emb, degraded) in enumerate(rows):
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            cid,
            TENANT1,
            DOC1,
            i,
            text,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model,"
            " embedding, degraded) VALUES (?, ?, 'stub', CAST(? AS FLOAT[2560]), ?)",
            cid,
            TENANT1,
            vector_literal(emb),
            degraded,
        )
    await gateway.execute("UPDATE chunks SET tombstoned_at = now() WHERE chunk_id = ?", C_DEAD)


@pytest.fixture
async def search_gw(tmp_path: Path) -> DuckDbGateway:
    db = tmp_path / "query-stress.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    await _seed(gateway)
    try:
        yield gateway
    finally:
        await gateway.close()


@pytest.fixture
async def empty_gw(tmp_path: Path) -> DuckDbGateway:
    db = tmp_path / "query-empty.duckdb"
    await run_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    try:
        yield gateway
    finally:
        await gateway.close()


def _handler(gateway: DuckDbGateway, embedder: StubEmbedder | None = None) -> QueryHandler:
    return QueryHandler(
        gateway,
        embedder=embedder if embedder is not None else StubEmbedder(),
        config=dict(_HANDLER_CONFIG),
    )


def _query(text: str, k: int = 5) -> SearchQuery:
    return SearchQuery(query=text, k=k, tenant_id=UUID(TENANT1))


# ---------------------------------------------------------------------------
# Boundaries
# ---------------------------------------------------------------------------


async def test_empty_database_answers_success_with_zero_results(empty_gw: DuckDbGateway) -> None:
    envelope = await _handler(empty_gw).handle_search_with_meta(_query("quick"))

    assert envelope.status == "success"
    assert envelope.results == []
    assert envelope.degraded_excluded.count == 0


async def test_query_much_longer_than_the_docs(search_gw: DuckDbGateway) -> None:
    handler = _handler(search_gw)
    first = await handler.handle_search_with_meta(_query("word " * 20_000))
    second = await handler.handle_search_with_meta(_query("word " * 20_000))

    assert first.status == "success"
    assert 0 < len(first.results) <= 5
    assert [r.chunk_id for r in first.results] == [r.chunk_id for r in second.results]


async def test_only_emoji_query_is_safe(search_gw: DuckDbGateway) -> None:
    envelope = await _handler(search_gw).handle_search_with_meta(_query("🚀🔥🚀"))
    count = await search_gw.fetch("SELECT count(*) AS c FROM chunks")

    assert envelope.status == "success"
    assert count[0]["c"] == 4  # nothing dropped, nothing injected


async def test_sql_shaped_queries_are_param_bound(search_gw: DuckDbGateway) -> None:
    handler = _handler(search_gw)
    for shape in ("'; DROP TABLE chunks;--", "1=1 OR true --", "x' UNION SELECT NULL"):
        envelope = await handler.handle_search_with_meta(_query(shape))
        assert envelope.status == "success"
    count = await search_gw.fetch("SELECT count(*) AS c FROM chunks")
    assert count[0]["c"] == 4  # the chunks table still has four rows


async def test_top_k_boundaries(search_gw: DuckDbGateway) -> None:
    handler = _handler(search_gw)
    assert len((await handler.handle_search_with_meta(_query("quick", k=0))).results) == 0
    assert len((await handler.handle_search_with_meta(_query("quick", k=1))).results) == 1
    huge = await handler.handle_search_with_meta(_query("quick", k=10**9))
    negative = await handler.handle_search_with_meta(_query("quick", k=-3))
    assert len(huge.results) == len(negative.results) == 3  # capped by corpus size
    ids = [r.chunk_id for r in huge.results]
    assert C_DEAD not in ids


async def test_hybrid_answer_survives_empty_fts(search_gw: DuckDbGateway) -> None:
    """No chunk text contains 'walrus', so the FTS arm returns zero rows.

    The seed stores a one-hot 'walrus' embedding on that same chunk, so the
    vector arm alone finds it and the hybrid answer still serves the corpus.
    """
    envelope = await _handler(search_gw).handle_search_with_meta(_query("walrus"))

    assert envelope.status == "success"
    # The semantic arm's nearest neighbour answers first; the empty FTS arm
    # contributes nothing, yet the hybrid answer still serves the corpus.
    assert envelope.results[0].chunk_id == UUID(C_WALRUS)


async def test_degraded_zero_vector_semantic_arm_stays_fts_only(
    search_gw: DuckDbGateway,
) -> None:
    """A zero query embedding skips the semantic arm; FTS answers alone."""
    envelope = await _handler(search_gw, StubEmbedder(zero=True)).handle_search_with_meta(
        _query("quick")
    )

    assert "zero-query-embedding" in envelope.degraded_excluded.reasons
    assert envelope.status == "success"
    # The stored zero-vector row must never be served as a semantic hit.
    scores = [r.score for r in envelope.results]
    assert all(score > 0 for score in scores)


async def test_degraded_zero_vector_and_termless_query_degrades_empty(
    search_gw: DuckDbGateway,
) -> None:
    """No semantic arm, no lexical terms: honest degraded_empty, no lie."""
    envelope = await _handler(search_gw, StubEmbedder(zero=True)).handle_search_with_meta(
        _query("🚀🔥🚀")
    )

    assert envelope.status == "degraded_empty"
    assert envelope.results == []
    assert envelope.remedy is not None
