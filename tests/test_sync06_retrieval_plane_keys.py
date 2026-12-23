"""SYNC-06 behavior tests: the six re-landed retrieval-plane config keys.

The keys left develop as dead keys (#579, gaps G06/G21-G23/G29) and
re-land here with real readers (#748 measured table, SYNC-06). Each key
gets an on/off behavior test; the refusal gates live in
test_backend_gates.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_OID, uuid5

import pytest
import yaml
from _research_duckdb_seeds import seed_ask_fixture

from corpus_kb._setup.validate_configs_keys import RUNTIME_CONFIG_KEYS
from corpus_kb.cli.cli_serve import resolve_transport, start
from corpus_kb.config import get_default_config
from corpus_kb.handlers.coding_ops import code_batch, coding_concurrency
from corpus_kb.handlers.query_vector_rows import fts_vector_expression
from corpus_kb.research import fts_duckdb
from corpus_kb.research.retrieval_settings import load_retrieval_settings

REPO = Path(__file__).resolve().parents[1]
PACKAGED_YAML = REPO / "src" / "corpus_kb" / "config.yaml"

SYNC06_KEYS: dict[str, object] = {
    "retrieval.fts_rebuild_debounce_s": 0.0,
    "retrieval.qa_context_in_fts": False,
    "retrieval.vector_index": True,
    "storage.vector_type": "halfvec",
    "server.transport": "http",
    "research.coding.concurrency": 1,
}


# ---------------------------------------------------------------------------
# Lockstep: the six leaves exist on both sides with the shipped defaults.
# ---------------------------------------------------------------------------


def _leaf(tree: dict[str, Any], dotted: str) -> object:
    node: object = tree
    for part in dotted.split("."):
        assert isinstance(node, dict), dotted
        node = cast(dict[str, object], node)[part]
    return node


def test_sync06_keys_lockstep_defaults_and_packaged() -> None:
    defaults = cast(dict[str, Any], get_default_config())
    packaged = cast(dict[str, Any], yaml.safe_load(PACKAGED_YAML.read_text(encoding="utf-8")))
    for dotted, expected in SYNC06_KEYS.items():
        assert _leaf(defaults, dotted) == expected, dotted
        assert _leaf(packaged, dotted) == expected, dotted


def test_sync06_keys_are_runtime_config_keys() -> None:
    expected_types = {
        "retrieval.fts_rebuild_debounce_s": float,
        "retrieval.qa_context_in_fts": bool,
        "retrieval.vector_index": bool,
        "storage.vector_type": str,
        "server.transport": str,
        "research.coding.concurrency": int,
    }
    for dotted, expected in expected_types.items():
        assert RUNTIME_CONFIG_KEYS.get(dotted) is expected, dotted


# ---------------------------------------------------------------------------
# retrieval.fts_rebuild_debounce_s: research FTS rebuild rate limit (duckdb).
# ---------------------------------------------------------------------------


@pytest.fixture
async def _fts_gateway(tmp_path: Path):
    from corpus_kb._setup.migrate import run_migrations
    from corpus_kb.storage.duckdb_gateway import DuckDbGateway
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

    dsn = duckdb_path_to_conn_string(str(tmp_path / "sync06_fts.duckdb"))
    await run_migrations(dsn)
    gateway = await DuckDbGateway.connect(dsn)
    await seed_ask_fixture(dsn)
    fts_duckdb.reset_fts_debounce()
    yield gateway
    fts_duckdb.reset_fts_debounce()
    await gateway.close()


async def _exchange_docs(gateway) -> int:
    return int(await gateway.fetchval("SELECT count(*) FROM fts_main_research_exchanges.docs"))


async def test_fts_debounce_off_rebuilds_on_every_miss(_fts_gateway) -> None:
    gateway = _fts_gateway
    assert await fts_duckdb.ensure_research_fts(gateway, debounce_s=0.0) is True
    # A delete drops the table count below the index watermark: the next
    # call with the debounce OFF must rebuild again.
    await gateway.execute(
        "DELETE FROM research_exchanges WHERE exchange_id IN"
        " (SELECT exchange_id FROM research_exchanges LIMIT 1)"
    )
    assert await fts_duckdb.ensure_research_fts(gateway, debounce_s=0.0) is True


async def test_fts_debounce_on_skips_rebuild_inside_window(_fts_gateway) -> None:
    gateway = _fts_gateway
    assert await fts_duckdb.ensure_research_fts(gateway, debounce_s=0.0) is True
    docs_before = await _exchange_docs(gateway)
    await gateway.execute(
        "DELETE FROM research_exchanges WHERE exchange_id IN"
        " (SELECT exchange_id FROM research_exchanges LIMIT 1)"
    )
    # The rebuild is due, but one just ran: the debounce skips it and the
    # stale index stays in place for the next call after the window.
    assert await fts_duckdb.ensure_research_fts(gateway, debounce_s=9999.0) is False
    assert await _exchange_docs(gateway) == docs_before


def test_retrieval_settings_read_the_new_flags() -> None:
    settings = load_retrieval_settings(
        {
            "retrieval": {
                "fts_rebuild_debounce_s": 30.0,
                "qa_context_in_fts": True,
                "vector_index": False,
            }
        }
    )
    assert settings.fts_rebuild_debounce_s == 30.0
    assert settings.qa_context_in_fts is True
    assert settings.vector_index is False
    plain = load_retrieval_settings({})
    assert plain.fts_rebuild_debounce_s == 0.0
    assert plain.qa_context_in_fts is False
    assert plain.vector_index is True


# ---------------------------------------------------------------------------
# retrieval.qa_context_in_fts: Postgres FTS expression gains qa_context.
# ---------------------------------------------------------------------------

_PG_OFFLINE_CONFIG: dict[str, Any] = {
    "database": {"backend": "postgres", "connection_string": "postgresql://offline"},
    "embedding": {"provider": "ollama", "model": "offline-model", "dimensions": 8},
    "retrieval": {"self_query": {"enabled": False}},
}


def _pg_backend(config: dict[str, Any]):
    from corpus_kb.handlers.query_search_pg import PostgresSearchBackend

    return PostgresSearchBackend(embedder=_OfflineEmbedder(), config=config)


class _OfflineEmbedder:
    model = "offline-model"


def test_qa_context_in_fts_extends_pg_fts_expression() -> None:
    off = _pg_backend(_PG_OFFLINE_CONFIG)
    off_expression = fts_vector_expression(off._retrieval_settings.qa_context_in_fts)
    assert "qa_context" not in off_expression

    on_config = dict(_PG_OFFLINE_CONFIG)
    on_config["retrieval"] = {"self_query": {"enabled": False}, "qa_context_in_fts": True}
    on = _pg_backend(on_config)
    on_expression = fts_vector_expression(on._retrieval_settings.qa_context_in_fts)
    assert "chunks.qa_context->>'question'" in on_expression


# ---------------------------------------------------------------------------
# retrieval.vector_index: false forces the exact scan on the Postgres arms.
# ---------------------------------------------------------------------------


def _arm_request() -> dict[str, Any]:
    from corpus_kb.domain.models import SearchQuery

    query = SearchQuery(query="grid", tenant_id=uuid5(NAMESPACE_OID, "sync06"), k=3)
    return {
        "conn": None,
        "query": query,
        "semantic_query": "grid",
        "dynamic_predicates": [],
        "degraded_pred": "TRUE",
        "over_retrieve_n": 0,
        "reasons": [],
    }


@pytest.mark.asyncio
async def test_vector_index_false_threads_to_vector_arms(monkeypatch) -> None:
    import corpus_kb.handlers.query_search_pg as pg_module

    captured: dict[str, object] = {}

    async def fake_arm(*args: object, **kwargs: object):
        captured["vector_index"] = kwargs.get("vector_index")
        return [], None

    monkeypatch.setattr(pg_module, "ollama_vector_arm", fake_arm)

    config = dict(_PG_OFFLINE_CONFIG)
    config["retrieval"] = {"self_query": {"enabled": False}, "vector_index": False}
    backend = _pg_backend(config)
    await backend._vector_arm_rows(**_arm_request())
    assert captured["vector_index"] is False

    config["retrieval"] = {"self_query": {"enabled": False}}
    backend = _pg_backend(config)
    await backend._vector_arm_rows(**_arm_request())
    assert captured["vector_index"] is True


# ---------------------------------------------------------------------------
# server.transport: the transport a bare `corpus-kb start` uses.
# ---------------------------------------------------------------------------


def test_resolve_transport_flag_wins_then_config_then_http() -> None:
    assert resolve_transport("stdio", {"server": {"transport": "sse"}}) == "stdio"
    assert resolve_transport(None, {"server": {"transport": "sse"}}) == "sse"
    assert resolve_transport(None, {}) == "http"
    assert resolve_transport(None, get_default_config()) == "http"


def test_cli_start_omits_transport_flag_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, list[str]] = {}

    def fake_main(argv: list[str]) -> None:
        captured["argv"] = argv

    monkeypatch.setattr("corpus_kb.server_wiring.main", fake_main)
    monkeypatch.setattr(
        "corpus_kb.config.load_config", lambda *a, **k: {"server": {"transport": "sse"}}
    )
    start(transport=None, port=8010, host=None, ui=None)
    assert captured["argv"][:2] == ["--transport", "sse"]

    monkeypatch.setattr("corpus_kb.config.load_config", lambda *a, **k: {})
    start(transport=None, port=8010, host=None, ui=None)
    assert captured["argv"][:2] == ["--transport", "http"]

    start(transport="stdio", port=8010, host=None, ui=None)
    assert captured["argv"][:2] == ["--transport", "stdio"]


# ---------------------------------------------------------------------------
# research.coding.concurrency: the coding cell batch worker count.
# ---------------------------------------------------------------------------


def test_coding_concurrency_typed_read() -> None:
    assert coding_concurrency({}) == 1
    assert coding_concurrency({"research": {"coding": {"concurrency": 4}}}) == 4
    with pytest.raises(ValueError):
        coding_concurrency({"research": {"coding": {"concurrency": 0}}})
    with pytest.raises(ValueError):
        coding_concurrency({"research": {"coding": {"concurrency": True}}})


def _cell(i: int) -> dict[str, Any]:
    return {"chunk_id": uuid5(NAMESPACE_OID, f"cell-{i}"), "code_ids": ["c1"]}


def _batch_kwargs(tenant: str) -> dict[str, Any]:
    return {
        "tenant_id": uuid5(NAMESPACE_OID, tenant),
        "cells": [_cell(0), _cell(1), _cell(2)],
        "coder": "ollama",
        "model": "offline-model",
        "call_fn": None,
        "batch_id": "b0",
        "coding_pass": 1,
        "bands": None,
    }


@pytest.mark.asyncio
async def test_code_batch_concurrency_one_is_sequential(monkeypatch) -> None:
    import corpus_kb.handlers.coding_ops as ops

    events: list[str] = []

    async def fake_dispatch(pool, tenant_id, chunk_id, code_ids, **kwargs):
        n = len(events) // 2
        events.append(f"start-{n}")
        await asyncio.sleep(0.01)
        events.append(f"end-{n}")
        return {"status": "success", "written": 0, "code_ids": code_ids}

    async def fake_paradigm(pool, tenant):
        return "deductive"

    monkeypatch.setattr(ops, "dispatch_chunk", fake_dispatch)
    monkeypatch.setattr(ops, "coding_concurrency", lambda config=None: 1)
    monkeypatch.setattr(ops, "judgment_mean_enabled", lambda config=None: False)
    monkeypatch.setattr(ops, "active_paradigm", fake_paradigm)
    kwargs = _batch_kwargs("t1")
    result = await code_batch(None, **kwargs)
    assert events == ["start-0", "end-0", "start-1", "end-1", "start-2", "end-2"]
    assert result["cells_coded"] == 3


@pytest.mark.asyncio
async def test_code_batch_concurrency_two_overlaps_and_keeps_order(monkeypatch) -> None:
    import corpus_kb.handlers.coding_ops as ops

    state = {"active": 0, "peak": 0}
    order: list[str] = []

    async def fake_dispatch(pool, tenant_id, chunk_id, code_ids, **kwargs):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.01)
        state["active"] -= 1
        order.append(str(chunk_id))
        return {"status": "success", "written": 0, "code_ids": code_ids}

    monkeypatch.setattr(ops, "dispatch_chunk", fake_dispatch)

    async def fake_paradigm(pool, tenant):
        return "deductive"

    monkeypatch.setattr(ops, "judgment_mean_enabled", lambda config=None: False)
    monkeypatch.setattr(ops, "active_paradigm", fake_paradigm)
    kwargs = _batch_kwargs("t2")
    result = await code_batch(None, **kwargs, concurrency=2)
    assert state["peak"] == 2
    assert [str(c["chunk_id"]) for c in kwargs["cells"]] == order
    assert result["cells_coded"] == 3


@pytest.mark.asyncio
async def test_code_batch_concurrent_one_bad_cell_does_not_abort(monkeypatch) -> None:
    import corpus_kb.handlers.coding_ops as ops

    async def fake_dispatch(pool, tenant_id, chunk_id, code_ids, **kwargs):
        if code_ids == ["boom"]:
            raise RuntimeError("cell exploded")
        return {"status": "success", "written": 0, "code_ids": code_ids}

    monkeypatch.setattr(ops, "dispatch_chunk", fake_dispatch)

    async def fake_paradigm(pool, tenant):
        return "deductive"

    monkeypatch.setattr(ops, "judgment_mean_enabled", lambda config=None: False)
    monkeypatch.setattr(ops, "active_paradigm", fake_paradigm)
    kwargs = _batch_kwargs("t3")
    kwargs["cells"] = [
        _cell(3),
        {"chunk_id": uuid5(NAMESPACE_OID, "cell-bad"), "code_ids": ["boom"]},
    ]
    result = await code_batch(None, **kwargs, concurrency=2)
    assert result["cells_rejected"] == 1
    assert result["cells_coded"] == 1


async def test_research_search_passes_the_configured_debounce(
    _fts_gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config-to-pipeline hop: research_search hands the reader's
    ``fts_rebuild_debounce_s`` to ``ensure_research_fts`` (retrieval.py's
    only debounce call site). OFF (0.0) and ON (nonzero) both ride through.
    """
    from uuid import UUID

    from _research_duckdb_seeds import PROJECT, TENANT

    from corpus_kb.projections.research._embed import ResearchEmbedder
    from corpus_kb.rag.embedder import FakeEmbedder
    from corpus_kb.research.retrieval import ResearchQuery, research_search
    from corpus_kb.research.retrieval_settings import RetrievalSettings

    gateway = _fts_gateway
    seen: list[float] = []
    real_ensure = fts_duckdb.ensure_research_fts

    async def recording_ensure(conn: object, debounce_s: float) -> bool:
        seen.append(float(debounce_s))
        return await real_ensure(conn, debounce_s=debounce_s)

    monkeypatch.setattr("corpus_kb.research.retrieval.ensure_research_fts", recording_ensure)

    embedder = ResearchEmbedder(
        None, FakeEmbedder({"embedding": {"dimensions": 1024}}), gateway=gateway
    )
    query = ResearchQuery(
        query="grid investment plan",
        tenant_id=UUID(TENANT),
        project_id=UUID(PROJECT),
        k=5,
        rerank=False,
    )
    for debounce in (0.0, 30.0):
        seen.clear()
        settings = load_retrieval_settings({"retrieval": {"fts_rebuild_debounce_s": debounce}})
        assert isinstance(settings, RetrievalSettings)
        await research_search(gateway, embedder, query, retrieval_settings=settings)
        assert seen == [debounce]
