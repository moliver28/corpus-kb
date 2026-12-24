"""Guard: the DuckDB FTS lifecycle must write no second state table.

Split from tests/test_duckdb_rag.py (review finding #11): the guard test
pushed that module past the 250-line soft limit, so it lives here with
its own imports and fixtures.

No private seam is used: the information_schema queries run on the
public ``DuckDbGateway`` handle that the fixture owns (the same
tmp-``.duckdb`` fixture pattern as tests/test_duckdb_rag.py), not on
``backend._gw``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_rag import DuckDbRagBackend
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

DIM = 4


class StubEmbedder:
    """Fixed hash-free vectors: keyword pick, zero when unknown."""

    def __init__(self) -> None:
        self.by_keyword = {"alpha": [1.0, 0.0, 0.0, 0.0]}

    def embed(self, text: str) -> list[float]:
        for keyword, vector in self.by_keyword.items():
            if keyword in text:
                return list(vector)
        return [0.0] * DIM


@pytest.fixture
async def rag(tmp_path: Path) -> AsyncIterator[tuple[DuckDbRagBackend, DuckDbGateway]]:
    gw = await DuckDbGateway.connect(duckdb_path_to_conn_string(str(tmp_path / "guard.duckdb")))
    backend = DuckDbRagBackend(gw, StubEmbedder(), dimensions=DIM)
    await backend.initialize()
    yield backend, gw
    await gw.close()


async def test_lifecycle_writes_no_second_state_table(
    rag: tuple[DuckDbRagBackend, DuckDbGateway],
) -> None:
    """Issue #695 guard: the docs-count watermark needs no stamp table.

    The retired ``rag_fts_stamp`` module kept a second state table whose
    row count could not see a dropped index. The shared watermark reads
    the index's own docs count, so the backend must never create that
    table again.
    """
    backend, gw = rag
    await backend.ingest(
        str(uuid4()),
        [
            {
                "node_id": str(uuid4()),
                "text": "alpha grain news",
                "embedding": [1.0, 0.0, 0.0, 0.0],
            }
        ],
    )
    await backend.initialize()
    stamps = await gw.fetch(
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema = 'main' AND lower(table_name) = 'rag_fts_stamp'"
    )
    assert stamps == [], "the FTS lifecycle must not write a second state table"
    nodes = await gw.fetchval(
        "SELECT count(*) FROM information_schema.tables"
        " WHERE table_schema = 'main' AND table_name = 'rag_nodes'"
    )
    assert nodes == 1
