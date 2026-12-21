"""``topics.enabled`` with the REAL bertopic stack on the real DuckDB backend.

The unit files fake the bertopic module (test_topics_engine.py) or probe
a canned pool (test_topics_ops.py); with the ``[topics]`` extra installed
locally this file runs the live BERTopic fit over a migrated tmp
``.duckdb`` — seed ≥ the build floor of embedded chunks, then:

- the flag off answers the honest no-op (default posture);
- the flag on fits real topics, writes them through migration 026's
  writer, and ``topics_list`` reads them back;
- the LLM reduction degrades honestly against a missing model: the
  c-TF-IDF labels survive and the note names the fallback (the live
  model is not pulled in this environment).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("bertopic")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import topics_tools

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
# 40 points, not 12: UMAP's default n_neighbors (15) must stay below the
# corpus size. A smaller corpus truncates n_neighbors to n-1 and the tiny
# neighborhood graph sometimes collapses both clusters into HDBSCAN noise,
# so the fit flipped to an empty topic list between runs.
CHUNK_COUNT = 40

CLUSTER_A = "quantum computing research advances qubit coherence today"
CLUSTER_B = "garden compost soil watering tomatoes harvest autumn"
CHUNK_TEXTS = [CLUSTER_A if i % 2 == 0 else CLUSTER_B for i in range(CHUNK_COUNT)]


def _stub_vector(text: str) -> list[float]:
    """One-hot on a two-bucket split: BERTopic's separation is trivial.

    Cluster A sits on bucket 64, cluster B on bucket 1920 — far apart in
    cosine space, so the fit is stable across processes and runs.
    """
    vec = [0.0] * STUB_DIMS
    bucket = 64 if text.startswith("quantum") else 1920
    vec[bucket] = 1.0
    return vec


def _config(llm_reduction: bool) -> dict[str, Any]:
    return {
        "topics": {
            "enabled": True,
            "method": "bertopic",
            "llm_reduction": llm_reduction,
            "llm": "qwen3:4b",
            "llm_base_url": "http://localhost:11434",
            "min_topic_size": 2,
            "fixture_dir": "tests/fixtures/topics_recorded",
            "live_fallback": False,
        },
        "database": {"backend": "duckdb"},
    }


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "topics.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    # Seed the floor-plus corpus: distinct docs, embedded chunk vectors.
    doc_ids = [f"d{i:08x}-1111-1111-1111-111111111111" for i in range(CHUNK_COUNT)]
    for i, (doc, text) in enumerate(zip(doc_ids, CHUNK_TEXTS, strict=True)):
        await gateway.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
            " VALUES (?, ?, ?, 'text', ?)",
            doc,
            TENANT,
            f"seed-{i}.md",
            f"hash-{i}",
        )
        chunk_id = f"c{i:08x}-2222-2222-2222-222222222222"
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, 0, ?)",
            chunk_id,
            TENANT,
            doc,
            text,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, 'stub', CAST(? AS FLOAT[2560]), FALSE)",
            chunk_id,
            TENANT,
            vector_literal(_stub_vector(text)),
        )
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


async def test_flag_off_is_the_honest_noop(gw: DuckDbGateway) -> None:
    config = _config(llm_reduction=False)
    config["topics"]["enabled"] = False
    result = await topics_tools.topics_build(gw, config=config, tenant_id=TENANT)
    assert result["status"] == "disabled", result


async def test_flag_on_fits_real_bertopic_and_writes_the_rows(
    gw: DuckDbGateway,
) -> None:
    result = await topics_tools.topics_build(
        gw, config=_config(llm_reduction=False), tenant_id=TENANT
    )
    assert result["status"] == "success", result
    topics = result["topics"]
    assert isinstance(topics, list) and topics, result
    rows = await gw.fetch("SELECT count(*) AS n FROM topics WHERE tenant_id = $1", TENANT)
    assert int(rows[0]["n"]) >= 1, "the build must write its topics"

    listing = await topics_tools.topics_list(gw, config=_config(False), tenant_id=TENANT)
    assert listing["status"] == "success", listing
    listed = listing["topics"]
    assert listed, "topics_list must read the written build back"
    labels = {str(t.get("label", "")) for t in listed}
    assert any(label for label in labels)


async def test_llm_reduction_degrades_honestly_without_the_model(
    gw: DuckDbGateway,
) -> None:
    """llm_reduction: true with the model absent keeps the c-TF-IDF labels."""
    result = await topics_tools.topics_build(
        gw, config=_config(llm_reduction=True), tenant_id=TENANT
    )
    assert result["status"] == "success", result
    # The envelope carries the reduction outcome; a missing or slow model
    # must never fail the build (the exact fallback note wording is pinned
    # in tests/test_topics_reduction.py).
    assert result.get("reduction") is not None
    topics = result["topics"]
    assert topics, "the build must still land topics with the fallback labels"
