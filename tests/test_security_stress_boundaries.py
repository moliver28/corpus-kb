"""Security stress: payload boundaries and oversized graph parameters.

Pins the NUL-byte ingest roundtrip, negative/absurd row and limit
parameters returning typed validation envelopes, and graph depth/limit
ceilings refusing oversize values before any store call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from starlette.testclient import TestClient

pytest.importorskip("duckdb")

import corpus_kb.tools.ingest_common
from corpus_kb._setup.migrate import run_migrations
from corpus_kb.api.http import create_http_app
from corpus_kb.errors import ValidationError
from corpus_kb.handlers.graph_handler import BFS_MAX_DEPTH, GraphHandler
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
from corpus_kb.storage.gateway import DuckDbGateway
from corpus_kb.storage.graph_sql import MAX_NEIGHBOR_HOPS
from corpus_kb.storage.graph_store import GraphStore

TENANT = "00000000-0000-0000-0000-000000000001"
STUB_DIMS = 2560
ENTITY_ID = "00000000-0000-0000-0000-000000000002"


def _config() -> dict[str, Any]:
    return {
        "database": {"backend": "duckdb"},
        "embedding": {"model": "stub-embed", "dimensions": STUB_DIMS},
        "graph": {"extract_entities": False},
        "ingest": {"contextualize": {"enabled": False}},
    }


def _stub_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_embed(
        chunks: list[Any],
        config: dict[str, Any],
        pool: Any = None,
        text_override: dict[str, str] | None = None,
        document_text: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        for chunk in chunks:
            chunk.embedding = [0.1] * STUB_DIMS
        if meta is not None:
            meta["embedding_mode"] = "pooled"
        return False, None

    monkeypatch.setattr(corpus_kb.tools.ingest_common, "embed_chunks", fake_embed)


@pytest.fixture
async def gateway(tmp_path: Path) -> Any:
    path = tmp_path / "security-stress.duckdb"
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gw = await DuckDbGateway.connect(str(path))
    try:
        yield gw
    finally:
        await gw.close()


def _dummy_graph_getter():
    return _DummyGraphHandler()


async def test_nul_bytes_survive_ingest_byte_for_byte(
    gateway: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_embed(monkeypatch)
    text = "before\x00after\x00\x01tail"
    result = await corpus_kb.tools.ingest_common.run_pipeline(
        text, "text", "nul.bin", _config(), gateway, TENANT
    )
    assert result["status"] == "success"
    rows = await gateway.fetch("SELECT text FROM chunks ORDER BY chunk_index")
    assert [row["text"] for row in rows] == [text]
    assert result["size_bytes"] == len(text.encode("utf-8"))


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/documents", {"limit": "-1"}),
        ("/api/documents", {"limit": str(10**30)}),
        ("/api/documents", {"limit": "abc"}),
        ("/api/documents", {"offset": "-5"}),
        ("/api/entities", {"limit": "-5"}),
        ("/api/graph/relations/00000000-0000-0000-0000-000000000000", {"limit": "-1"}),
    ],
)
def test_bad_row_params_answer_typed_envelopes(path: str, params: dict[str, str]) -> None:
    client = TestClient(create_http_app(), raise_server_exceptions=False)
    response = client.get(path, params=params)
    assert response.status_code == 400
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["error_type"] == "validation_error"


class _DummyGraphHandler:
    async def handle_graph_neighbors(self, *args: object, **kwargs: object) -> dict[str, object]:
        return {"status": "success", "result": []}

    async def handle_graph_traverse(self, *args: object, **kwargs: object) -> dict[str, object]:
        return {"status": "success", "result": [], "truncated": False}

    async def handle_bfs(self, *args: object, **kwargs: object) -> list[object]:
        return []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/graph/neighbors", {"entity_id": ENTITY_ID, "hops": -1}),
        ("/api/graph/neighbors", {"entity_id": ENTITY_ID, "hops": 10**30}),
        ("/api/graph/neighbors", {"entity_id": ENTITY_ID, "limit": 10**30}),
        ("/api/graph/traverse", {"entity_id": ENTITY_ID, "max_depth": -2}),
        ("/api/graph/traverse", {"entity_id": ENTITY_ID, "max_depth": 10**30}),
        ("/api/graph/bfs", {"start_entity_id": ENTITY_ID, "max_depth": 10**30}),
    ],
)
def test_graph_routes_refuse_oversize_params(
    path: str, body: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    from corpus_kb.handlers import graph_handler

    monkeypatch.setattr(graph_handler, "get_graph_handler", _dummy_graph_getter)
    client = TestClient(create_http_app(), raise_server_exceptions=False)
    response = client.post(path, json=body)
    assert response.status_code == 400
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["error_type"] == "validation_error"


class _NoCallStore:
    async def neighbors(self, *args: object, **kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("store must not be called for oversize parameters")

    async def traverse(self, *args: object, **kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("store must not be called for oversize parameters")

    async def bfs(self, *args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("store must not be called for oversize depth")


async def test_graph_handler_caps_hops_depth_and_limit_before_the_store() -> None:
    handler = GraphHandler(cast(GraphStore, _NoCallStore()))
    tenant = UUID(TENANT)
    entity = UUID(ENTITY_ID)
    with pytest.raises(ValidationError):
        await handler.handle_graph_neighbors(tenant, entity, hops=MAX_NEIGHBOR_HOPS + 1)
    with pytest.raises(ValidationError):
        await handler.handle_graph_neighbors(tenant, entity, hops=1, limit=10_001)
    with pytest.raises(ValidationError):
        await handler.handle_graph_traverse(tenant, entity, max_depth=26)
    with pytest.raises(ValidationError):
        await handler.handle_graph_traverse(tenant, entity, max_depth=2, limit=10**30)
    with pytest.raises(ValidationError):
        await handler.handle_bfs(tenant, entity, max_depth=BFS_MAX_DEPTH + 1)
