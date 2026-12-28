"""Hermetic latency-budget pins for the current paths (not live Ollama).

Four core bench-battery paths are pinned one test each: a single-document
ingest with embeddings stubbed, an FTS query, a vector query, and an HTTP
route round-trip. Every path runs on a migrated scratch DuckDB store with
deterministic stubs, so the module is collectable without Ollama or
Postgres and carries no ``ollama`` marker.

Budget table
============
Calibration runs once at import: the median of five runs of a fixed
pure-Python loop (``_CALIBRATION_MS``). Each ceiling is
``min(absolute_ceiling, class_multiplier * calibration)``. No class
multiplier goes above 50x calibration; the absolute ceiling caps an
unusually slow runner.

| Path                 | Class | Absolute ceiling | Runner cap |
|----------------------|-------|------------------|------------|
| ingest_single        | write | 10 000 ms        | 50x cal    |
| fts_query            | read  | 5 000 ms         | 25x cal    |
| vector_query         | read  | 5 000 ms         | 25x cal    |
| api_route_round_trip | route | 10 000 ms        | 50x cal    |

This suite pins CURRENT-path budgets only. The int8 sieve plus float32
re-rank work (#811) is intentionally out of scope here.
"""

from __future__ import annotations

import time
from pathlib import Path
from statistics import median
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.api.http import create_http_app
from corpus_kb.domain.models import SearchQuery
from corpus_kb.handlers.query_handler import QueryHandler
from corpus_kb.storage.duckdb_search import DuckDbSearchBackend
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.storage.search_backend import SearchRequest
from corpus_kb.tools import ingest_common
from corpus_kb.utils.models import Chunk

pytest.importorskip("duckdb")

pytestmark = pytest.mark.asyncio

TENANT = "a0000000-0000-0000-0000-000000000001"
DIMS = 2560
CALIBRATION_ITERATIONS = 500_000
CALIBRATION_SAMPLES = 5

#: path -> (absolute ceiling ms, runner-class multiplier <= 50x calibration)
_BUDGETS: dict[str, tuple[float, float]] = {
    "ingest_single": (10_000.0, 50.0),
    "fts_query": (5_000.0, 25.0),
    "vector_query": (5_000.0, 25.0),
    "api_route_round_trip": (10_000.0, 50.0),
}

_HANDLER_CONFIG: dict[str, Any] = {
    "embedding": {"provider": "ollama"},
    "retrieval": {"exclude_degraded": True},
    "search": {"reranker": "none"},
    "reranking": {"enabled": False},
}

_SEED_TEXTS = (
    "Pricing and churn drive onboarding questions.",
    "Participants discuss pricing in the second week.",
    "Adoption drops when onboarding is confusing.",
    "Churn rises after week two for one segment.",
    "Onboarding support answers pricing concerns.",
    "The group ranks pain points by segment.",
    "Conflicting statements mention pricing twice.",
    "Week two notes track churn and adoption.",
)


def _calibration_work(iterations: int) -> int:
    """A fixed pure-Python workload whose runtime tracks runner speed."""
    acc = 0
    for index in range(iterations):
        acc = (acc * 31 + index) % 1_000_003
    return acc


def _calibrate_once() -> float:
    samples: list[float] = []
    for _ in range(CALIBRATION_SAMPLES):
        started = time.perf_counter()
        _calibration_work(CALIBRATION_ITERATIONS)
        samples.append((time.perf_counter() - started) * 1000.0)
    return median(samples)


_CALIBRATION_MS = _calibrate_once()


def _embed(text: str) -> list[float]:
    """Deterministic bag-of-words vector (hermetic embedder stand-in)."""
    vector = [0.0] * DIMS
    for token in text.lower().split():
        vector[sum(ord(char) for char in token) % DIMS] += 1.0
    return vector


class StubEmbedder:
    """Sync embedder stand-in matching the QueryEmbedder protocol."""

    def embed(self, text: str) -> list[float]:
        return _embed(text)


def _budget_ms(path: str) -> float:
    absolute_ms, multiplier = _BUDGETS[path]
    return min(absolute_ms, multiplier * _CALIBRATION_MS)


def _assert_budget(path: str, elapsed_ms: float) -> None:
    absolute_ms, multiplier = _BUDGETS[path]
    ceiling = _budget_ms(path)
    assert elapsed_ms <= ceiling, (
        f"{path} took {elapsed_ms:.1f} ms, over the {ceiling:.1f} ms budget "
        f"(absolute ceiling {absolute_ms:.0f} ms, {multiplier:g}x calibration "
        f"{_CALIBRATION_MS:.2f} ms)"
    )


@pytest.fixture
async def migrated_gateway(tmp_path: Path):
    """A migrated scratch DuckDB gateway closed before teardown deletes."""
    path = tmp_path / "latency.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def _seed_corpus(gateway: DuckDbGateway) -> None:
    doc_id = str(uuid4())
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        doc_id,
        TENANT,
        "latency.md",
        "text",
        "latency-hash",
    )
    for index, text in enumerate(_SEED_TEXTS):
        chunk_id = str(uuid4())
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            chunk_id,
            TENANT,
            doc_id,
            index,
            text,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), ?)",
            chunk_id,
            TENANT,
            "stub",
            vector_literal(_embed(text)),
            False,
        )


def _search_request(gateway: DuckDbGateway, query: str) -> SearchRequest:
    return SearchRequest(
        conn=cast("Any", gateway),
        query=SearchQuery(query=query, k=10, tenant_id=UUID(TENANT)),
        semantic_query=query,
        dynamic_predicates=[],
        degraded_pred="AND cv.degraded = FALSE",
        over_retrieve_n=0,
        reasons=[],
    )


async def test_single_ingest_with_stubbed_embeddings_latency(
    migrated_gateway: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One text ingest through the real pipeline, embeddings stubbed."""

    async def fake_embed(
        chunks: list[Chunk],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            source = (text_override or {}).get(str(chunk.chunk_id), chunk.text)
            chunk.embedding = _embed(source)
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)
    config: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": DIMS},
        "graph": {"extract_entities": True},
        "extraction": {"backend": "regex"},
        "ingest": {"contextualize": {"enabled": False}},
    }
    started = time.perf_counter()
    envelope = await ingest_common.ingest_text(
        "Bench document 0. Participants discuss onboarding, adoption, pricing, and churn in"
        " week two. Segment 0 ranks pain points.",
        migrated_gateway,
        "text",
        config,
        source="bench/doc-0.txt",
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert envelope.get("status") in {"success", "partial"}, envelope
    _assert_budget("ingest_single", elapsed_ms)


async def test_fts_query_latency(migrated_gateway: DuckDbGateway) -> None:
    """One lexical-only search after the FTS index is built."""
    await _seed_corpus(migrated_gateway)
    backend = DuckDbSearchBackend(embedder=None, config=dict(_HANDLER_CONFIG))
    assert (await backend.search(_search_request(migrated_gateway, "pricing churn"))).lexical_rows

    started = time.perf_counter()
    outcome = await backend.search(_search_request(migrated_gateway, "pricing churn"))
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert outcome.lexical_rows, "the FTS query returned no rows"
    _assert_budget("fts_query", elapsed_ms)


async def test_vector_query_latency(migrated_gateway: DuckDbGateway) -> None:
    """One exact-scan vector arm query over the seeded vectors."""
    await _seed_corpus(migrated_gateway)
    backend = DuckDbSearchBackend(embedder=StubEmbedder(), config=dict(_HANDLER_CONFIG))
    warm_rows, warm_reason = await backend._vector_rows(
        _search_request(migrated_gateway, "pricing churn"),
        migrated_gateway,
        TENANT,
        10,
    )
    assert warm_rows and warm_reason is None

    started = time.perf_counter()
    rows, reason = await backend._vector_rows(
        _search_request(migrated_gateway, "pricing churn"),
        migrated_gateway,
        TENANT,
        10,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert rows and reason is None, f"vector arm failed: {reason}"
    _assert_budget("vector_query", elapsed_ms)


async def test_api_route_round_trip_latency(
    migrated_gateway: DuckDbGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One POST /api/search through the HTTP adapter and real handler."""
    await _seed_corpus(migrated_gateway)
    handler = QueryHandler(migrated_gateway, embedder=StubEmbedder(), config=dict(_HANDLER_CONFIG))
    monkeypatch.setattr("corpus_kb.handlers.query_handler.get_query_handler", lambda: handler)
    app = create_http_app()
    body = {"query": "pricing churn", "k": 10, "tenant_id": TENANT}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        warm = await client.post("/api/search", json=body)
        assert warm.status_code == 200 and warm.json().get("status") == "success", warm.text

        started = time.perf_counter()
        response = await client.post("/api/search", json=body)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get("status") == "success", payload
    assert payload.get("result"), payload
    _assert_budget("api_route_round_trip", elapsed_ms)
