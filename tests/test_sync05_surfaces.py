"""SYNC-05 surface wiring tests: HTTP, socket, MCP schemas, and plugin scope_args."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from corpus_kb.api import _socket_arms, _socket_rows
from corpus_kb.api.http import create_http_app
from corpus_kb.cli.cli_operations import build_inventory
from corpus_kb.handlers.query_integrity import DegradedExcluded, SearchEnvelope
from corpus_kb.mcp_server import build_mcp_server

SCOPED_OPS = (
    "search",
    "search_context",
    "search_similar",
    "ask",
    "ingest_file",
    "ingest_directory",
)


def _load_plugin_op_runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    plugin_dir = Path(__file__).resolve().parent.parent / "plugins" / "corpus-rag"
    monkeypatch.syspath_prepend(str(plugin_dir))
    spec = importlib.util.spec_from_file_location("_sync05_op_runner", plugin_dir / "op_runner.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plugin_scope_args_injects_scope_and_caller_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    op_runner = _load_plugin_op_runner(monkeypatch)
    inventory = build_inventory()
    rows = {row["name"]: row for row in inventory["operations"]}
    for op_name in SCOPED_OPS:
        injected = op_runner.scope_args(rows[op_name], {"k": 3}, "pid-1", "alpha")
        assert injected == {"k": 3, "scope": "alpha"}, op_name
        preserved = op_runner.scope_args(rows[op_name], {"k": 3, "scope": "mine"}, "pid-1", "alpha")
        assert preserved == {"k": 3, "scope": "mine"}, op_name
        noop = op_runner.scope_args(rows[op_name], {"k": 3}, None, None)
        assert noop == {"k": 3}, op_name


async def test_mcp_schemas_expose_scope_on_all_scoped_ops() -> None:
    server = build_mcp_server(object())
    tools = {tool.name: tool for tool in await server.list_tools()}
    for op_name in SCOPED_OPS:
        props = tools[op_name].input_schema.get("properties", {})
        assert "scope" in props, f"MCP tool {op_name} missing scope property"


def test_socket_specs_declare_scope_opt() -> None:
    for op_name in ("ingest_directory", "ask", "search_similar", "search_context"):
        opt_names = {opt.name for opt in _socket_rows._SPECS[op_name].opts}
        assert "scope" in opt_names, op_name


async def test_socket_ingest_file_forwards_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _FakeHandler:
        async def handle_ingest_file(self, cmd: Any) -> dict[str, Any]:
            seen["scope"] = cmd.scope
            return {"status": "success"}

    monkeypatch.setattr(
        "corpus_kb.handlers.command_handler.get_command_handler", lambda: _FakeHandler()
    )
    out = await _socket_arms._ingest_file(
        {"file_path": "a.txt", "scope": "alpha"}, "00000000-0000-0000-0000-000000000001"
    )
    assert out == {"status": "success"}
    assert seen["scope"] == "alpha"


def test_http_routes_forward_scope_with_declared_envelopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_pool() -> object:
        return object()

    async def fake_similar(pool: Any, chunk_id: str, **kw: Any) -> dict[str, Any]:
        captured["search_similar"] = kw.get("scope")
        return {"status": "success", "result": [], "reason": None, "remedy": None}

    async def fake_ask(query: str, **kw: Any) -> dict[str, Any]:
        captured["ask"] = kw.get("scope")
        return {
            "status": "empty",
            "result": {"answer": "", "sources": []},
            "degraded_excluded": {"count": 0, "reasons": []},
        }

    class _FakeQueryHandler:
        async def handle_search_context_with_meta(self, query: Any) -> SearchEnvelope:
            captured["search_context"] = query.scope
            return SearchEnvelope(
                status="success", results=[], degraded_excluded=DegradedExcluded()
            )

    class _FakeCommandHandler:
        async def handle_ingest_file(self, cmd: Any) -> dict[str, Any]:
            captured["ingest_file"] = cmd.scope
            return {"status": "success"}

        async def handle_ingest_directory(self, cmd: Any) -> dict[str, Any]:
            captured["ingest_directory"] = cmd.scope
            return {
                "status": "success",
                "directory": cmd.directory_path,
                "files_processed": 0,
                "total_documents": 0,
                "total_entities": 0,
                "results": [],
                "skipped": [],
            }

    monkeypatch.setattr("corpus_kb.api.research_http.research_pool", fake_pool)
    monkeypatch.setattr("corpus_kb.tools.search_tools.search_similar", fake_similar)
    monkeypatch.setattr("corpus_kb.tools.ask_tools.ask", fake_ask)
    monkeypatch.setattr(
        "corpus_kb.handlers.query_handler.get_query_handler", lambda: _FakeQueryHandler()
    )
    monkeypatch.setattr(
        "corpus_kb.handlers.command_handler.get_command_handler", lambda: _FakeCommandHandler()
    )

    client = TestClient(create_http_app())
    r1 = client.post(
        "/api/search/similar",
        json={"chunk_id": "00000000-0000-0000-0000-000000000001", "scope": "alpha"},
    )
    assert r1.status_code == 200
    assert set(r1.json()) == {"status", "result", "reason", "remedy"}

    r2 = client.post("/api/search/context", json={"query": "hello", "scope": "alpha"})
    assert r2.status_code == 200
    assert set(r2.json()) == {"status", "result", "degraded_excluded"}

    r3 = client.post("/api/ask", json={"query": "hello", "scope": "alpha"})
    assert r3.status_code == 200
    assert set(r3.json()) == {"status", "result", "degraded_excluded"}

    r4 = client.post("/api/ingest/file", json={"file_path": "a.txt", "scope": "alpha"})
    assert r4.status_code == 200

    r5 = client.post("/api/ingest/directory", json={"directory_path": ".", "scope": "beta"})
    assert r5.status_code == 200

    assert captured == {
        "search_similar": "alpha",
        "search_context": "alpha",
        "ask": "alpha",
        "ingest_file": "alpha",
        "ingest_directory": "beta",
    }
