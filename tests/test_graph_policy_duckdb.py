"""``graph_policy.mode: semantic_only`` through the REAL DuckDB pipeline.

The unit file (tests/test_graph_policy_routing.py) pins the routing over
a recording sink; nothing proved the policy against a real graph store.
This file runs the full ingest pipeline on a tmp ``.duckdb`` with a stub
extractor emitting one eligible and one held-back relation type, and a
test ontology marking exactly one type ``graph_eligible: false``:

- mode ``all`` (the default): both relations reach the graph store;
- mode ``semantic_only``: the held-back type never stores, the eligible
  one does, and the returned relation list stays complete (the caller's
  view is unchanged — the policy is a graph-write filter);
- the flag-off equivalence: absent policy == mode all.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from corpus_kb._setup.migrate import run_migrations
from corpus_kb.extraction import ExtractStats
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.tools import ingest_common
from corpus_kb.utils.models import Chunk, Entity, Relation

pytestmark = pytest.mark.asyncio

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560

TEXT_A = "Policy probe one: the eligible relation lives in this document."
TEXT_B = "Policy probe two: the held-back relation lives in this document."

TEST_ONTOLOGY = """entity_types:
  - Concept
relation_types:
  - SUPPORTS
  - {name: MENTIONS_SENTIMENT, graph_eligible: false}
"""


def _stub_vector(text: str) -> list[float]:
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
    return [((seed + i) % 997) / 997.0 + 0.001 for i in range(STUB_DIMS)]


def _config(mode: str | None, ontology_path: Path) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {
            "extract_entities": True,
            "ontology_path": str(ontology_path),
        },
        "ingest": {"contextualize": {"enabled": False}},
        "extraction": {"backend": "regex"},
    }
    if mode is not None:
        cfg["graph_policy"] = {"mode": mode}
    return cfg


@pytest.fixture
async def gw(tmp_path: Path):
    path = tmp_path / "policy-e2e.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(str(path))
    try:
        yield gateway
    finally:
        await gateway.close()
        for suffix in ("", ".wal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


@pytest.fixture
def ontology_file(tmp_path: Path) -> Path:
    p = tmp_path / "ontology.yaml"
    p.write_text(TEST_ONTOLOGY)
    return p


def _stub_extract(monkeypatch: pytest.MonkeyPatch, doc: str) -> None:
    """One SUPPORTS (eligible) + one MENTIONS_SENTIMENT (held back)."""

    async def fake_extract(
        chunks: list[Chunk],
        ontology: Any,
        source_document_id: str,
        config: dict[str, Any],
        pool: Any = None,
    ) -> tuple[list[Entity], list[Relation], str, ExtractStats]:
        eligible = Entity(
            name=f"Concept-{doc}-eligible",
            entity_type="CONCEPT",
            source_type="text",
            source_document_id=source_document_id,
            extractor_id="stub",
        )
        held = Entity(
            name=f"Concept-{doc}-held",
            entity_type="CONCEPT",
            source_type="text",
            source_document_id=source_document_id,
            extractor_id="stub",
        )
        rel_eligible = Relation(
            source_entity_id=eligible.entity_id,
            target_entity_id=held.entity_id,
            relation_type="SUPPORTS",
            chunk_id=chunks[0].chunk_id if chunks else None,
            extractor_id="stub",
            confidence=0.9,
        )
        rel_held = Relation(
            source_entity_id=held.entity_id,
            target_entity_id=eligible.entity_id,
            relation_type="MENTIONS_SENTIMENT",
            chunk_id=chunks[0].chunk_id if chunks else None,
            extractor_id="stub",
            confidence=0.9,
        )
        return (
            [eligible, held],
            [rel_eligible, rel_held],
            "stub",
            ExtractStats(backend="stub"),
        )

    monkeypatch.setattr(ingest_common, "extract_with_fallback", fake_extract)

    async def fake_embed(
        chunks: list[Chunk],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = _stub_vector(chunk.text)
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed)


async def _stored_relation_types(gateway: DuckDbGateway, doc: str) -> list[str]:
    rows = await gateway.fetch(
        "SELECT r.relation_type FROM relations r"
        " JOIN entities e ON e.entity_id = r.source_entity_id AND e.tenant_id = r.tenant_id"
        " WHERE r.tenant_id = $1 AND e.name LIKE $2"
        " ORDER BY r.relation_type",
        TENANT,
        f"%-{doc}-%",
    )
    return [r["relation_type"] for r in rows]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (None, ["MENTIONS_SENTIMENT", "SUPPORTS"]),
        ("all", ["MENTIONS_SENTIMENT", "SUPPORTS"]),
        ("semantic_only", ["SUPPORTS"]),
    ],
)
async def test_policy_mode_filters_graph_writes(
    gw: DuckDbGateway,
    ontology_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str | None,
    expected: list[str],
) -> None:
    doc = f"policy-{mode or 'absent'}"
    _stub_extract(monkeypatch, doc)
    result = await ingest_common.run_pipeline(
        TEXT_A,
        "text",
        doc,
        _config(mode, ontology_file),
        gw,
        TENANT,
    )
    assert result["status"] == "success", result
    # The envelope still counts BOTH relations: the policy is a graph-write
    # filter, not an extraction filter.
    assert result["relation_count"] == 2, result
    stored = await _stored_relation_types(gw, doc)
    assert stored == expected, (mode, stored)
