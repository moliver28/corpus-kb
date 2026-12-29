"""Concurrent first-use strategy resolution is thread-safe.

Regression coverage for RB-06: the registry lock guards lazy initialization
and per-strategy import/registration, publishes ``_ready`` only after the
deferred table is populated, and restores a name when its import fails.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from corpus_kb.ingestion import registry


@pytest.fixture
def fresh_registry() -> Iterator[None]:
    """Save and restore the registry's module state around one test."""
    saved_ready = registry._ready
    saved_registry = dict(registry._REGISTRY)
    saved_deferred = dict(registry._DEFERRED)
    registry._ready = False
    registry._REGISTRY.clear()
    registry._DEFERRED.clear()
    try:
        yield
    finally:
        registry._ready = saved_ready
        registry._REGISTRY.clear()
        registry._REGISTRY.update(saved_registry)
        registry._DEFERRED.clear()
        registry._DEFERRED.update(saved_deferred)


def test_ten_threads_first_get_strategy_all_succeed(fresh_registry: None) -> None:
    """10 threads racing the first ``get_strategy('textbook')`` all succeed."""
    workers = 10
    barrier = threading.Barrier(workers)
    outcomes: list[str] = []
    outcomes_lock = threading.Lock()

    def _worker() -> None:
        barrier.wait()
        try:
            outcome = registry.get_strategy("textbook").name
        except Exception as exc:
            outcome = f"{type(exc).__name__}: {exc}"
        with outcomes_lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=_worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes == ["textbook"] * workers


def test_ready_is_published_after_deferred_builtins_are_populated(
    fresh_registry: None,
) -> None:
    """The deferred table is complete whenever ``_ready`` becomes true."""
    registry._ensure_ready()
    assert registry._ready is True
    assert "textbook" in registry._DEFERRED or "textbook" in registry._REGISTRY


def test_failed_import_restores_the_deferred_name(
    fresh_registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed strategy import leaves the name deferred for the next call."""
    original_import = registry.importlib.import_module

    def _fail_textbook(name: str) -> object:
        if name == "corpus_kb.ingestion.strategies.textbook":
            raise ImportError("simulated import failure")
        return original_import(name)

    monkeypatch.setattr(registry.importlib, "import_module", _fail_textbook)
    with pytest.raises(ImportError, match="simulated import failure"):
        registry.get_strategy("textbook")
    assert "textbook" in registry._DEFERRED
    assert "textbook" not in registry._REGISTRY

    monkeypatch.setattr(registry.importlib, "import_module", original_import)
    assert registry.get_strategy("textbook").name == "textbook"
