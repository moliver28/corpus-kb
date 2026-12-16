"""The tool-path embedder cache: one embedder per (config, pool) pair.

The tool/MCP/CLI search path built a fresh embedder (and HTTP client) per
call. The cache keys on the embedding config block plus pool identity, is
bounded at 8, and re-builds when the config changes.
"""

from __future__ import annotations

from typing import Any

import pytest

import corpus_kb.tools.search_tools as st


@pytest.fixture()
def _clear_cache() -> Any:
    before = dict(st._EMBEDDER_CACHE)
    st._EMBEDDER_CACHE.clear()
    yield
    st._EMBEDDER_CACHE.clear()
    st._EMBEDDER_CACHE.update(before)


def _fake_factory(calls: list[tuple[dict[str, Any], object]]):
    def _factory(cfg: dict[str, Any], pool: object):
        calls.append((cfg, pool))
        return object()

    return _factory


def test_cache_reuses_one_embedder_per_config(
    _clear_cache, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list = []
    monkeypatch.setattr("corpus_kb.rag.create_embedder", _fake_factory(calls))
    cfg = {"embedding": {"model": "m", "base_url": "http://127.0.0.1:11434"}}
    first = st._shared_embedder(cfg, None)
    second = st._shared_embedder(cfg, None)
    assert first is second
    assert len(calls) == 1


def test_cache_rebuilds_on_config_change(_clear_cache, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []
    monkeypatch.setattr("corpus_kb.rag.create_embedder", _fake_factory(calls))
    st._shared_embedder({"embedding": {"model": "m1"}}, None)
    st._shared_embedder({"embedding": {"model": "m2"}}, None)
    assert len(calls) == 2


def test_cache_stays_bounded(_clear_cache, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []
    monkeypatch.setattr("corpus_kb.rag.create_embedder", _fake_factory(calls))
    for n in range(20):
        st._shared_embedder({"embedding": {"model": f"m{n}"}}, None)
    assert len(st._EMBEDDER_CACHE) == st._EMBEDDER_CACHE_MAX
    assert len(calls) == 20
