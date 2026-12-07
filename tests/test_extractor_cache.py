"""Design F5(b): one extractor build per configuration per process.

The cache lives inside ``create_extractor`` — the ONE construction
point. Call-count contract: N factory calls with one configuration
build exactly one extractor; a config change builds fresh; after the
idle window the weights drop and the next call rebuilds (a second
build). The pipeline fallback chain keeps its exact behavior: the
pgml-rung failure still reaches the langextract rung, whose modified
config gets its own cache entry.
"""

from __future__ import annotations

import gc
import time
import weakref
from pathlib import Path
from typing import Any

import pytest

import corpus_kb.extraction.build_cache as cache
from corpus_kb.extraction.build_cache import (
    EXTRACTOR_IDLE_UNLOAD_SECONDS,
    cached_extractor,
    reset_extractor_cache,
)


class _Heavy:
    """A stand-in for a weight-holding extractor."""

    def __init__(self, name: str) -> None:
        self.name = name


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    reset_extractor_cache()
    yield None
    reset_extractor_cache()


@pytest.fixture()
def short_window(monkeypatch: pytest.MonkeyPatch) -> float:
    """Shrink the idle window the way the F4 test shrinks its constant."""
    monkeypatch.setattr(cache, "EXTRACTOR_IDLE_UNLOAD_SECONDS", 0.05)
    return float(cache.EXTRACTOR_IDLE_UNLOAD_SECONDS)


def _build_counter(built: list[str], name: str = "one") -> Any:
    def build() -> _Heavy:
        built.append(name)
        return _Heavy(name)

    return build


def _cache(backend: str, build: Any, config: Any = None, extra: Any = None) -> Any:
    return cached_extractor(backend, config or {}, None, extra, build)


def test_n_calls_build_exactly_one_extractor() -> None:
    built: list[str] = []
    extractors = [_cache("ml", _build_counter(built)) for _ in range(5)]
    assert all(e is extractors[0] for e in extractors)
    assert built == ["one"]


def test_config_change_builds_fresh_and_back_is_a_hit() -> None:
    built: list[str] = []
    a1 = _cache("ml", _build_counter(built, "ml1"), {"extraction": {"mode": "plain"}})
    b1 = _cache("langextract", _build_counter(built, "gl1"))
    a2 = _cache("ml", _build_counter(built, "ml2"), {"extraction": {"mode": "plain"}})
    assert built == ["ml1", "gl1"]  # the first identity came back from cache
    assert a1 is a2 and b1 is not a1


def test_gliner_revision_change_builds_fresh() -> None:
    built: list[str] = []
    _cache("gliner", _build_counter(built, "r1"), {"extraction": {"revision": "abc"}})
    _cache("gliner", _build_counter(built, "r2"), {"extraction": {"revision": "def"}})
    assert built == ["r1", "r2"]


def test_extra_examples_change_builds_fresh() -> None:
    built: list[str] = []
    _cache("ml", _build_counter(built, "s1"), extra=[{"text": "a"}])
    _cache("ml", _build_counter(built, "s2"), extra=[{"text": "b"}])
    _cache("ml", _build_counter(built, "s1b"), extra=[{"text": "a"}])
    assert built == ["s1", "s2"]  # the first seeds digest came back from cache


def test_idle_window_drops_weights_and_next_call_rebuilds(
    short_window: float,
) -> None:
    built: list[str] = []
    extractor = _cache("ml", _build_counter(built))
    ref = weakref.ref(extractor)
    del extractor  # the test must not hold the weights alive itself
    assert built == ["one"]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and cache.cache_size() > 0:
        time.sleep(0.01)
    gc.collect()
    assert ref() is None, "the extractor survived its idle unload window"
    assert cache.cache_size() == 0
    _cache("ml", _build_counter(built))
    assert built == ["one", "one"], "the post-unload call must rebuild (second build)"


def test_idle_constant_is_module_constant_not_config() -> None:
    assert isinstance(EXTRACTOR_IDLE_UNLOAD_SECONDS, float)
    assert EXTRACTOR_IDLE_UNLOAD_SECONDS > 0


def test_build_failure_caches_nothing() -> None:
    calls: list[str] = []

    def build() -> _Heavy:
        calls.append("try")
        raise ImportError("gliner missing")

    with pytest.raises(ImportError):
        _cache("ml", build)
    assert cache.cache_size() == 0
    with pytest.raises(ImportError):
        _cache("ml", build)
    assert calls == ["try", "try"]


def test_capacity_eviction_keeps_entries_bounded() -> None:
    built: list[str] = []
    keep = _cache("a", _build_counter(built, "a"))
    for i in range(cache._MAX_ENTRIES + 2):
        _cache(f"x{i}", _build_counter(built, f"x{i}"))
    assert cache.cache_size() <= cache._MAX_ENTRIES
    again = _cache("a", _build_counter(built, "a-again"))
    assert again is keep or built[-1] == "a-again"


def test_factory_n_calls_build_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The F5(b) contract at the real seam: N create_extractor calls, 1 build."""
    import corpus_kb.extraction as extraction

    built: list[int] = []

    class _FakeRegex:
        extractor_id = "regex"

        def __init__(self) -> None:
            built.append(1)

    monkeypatch.setattr(extraction, "RegexExtractor", _FakeRegex)
    config: dict[str, Any] = {"graph": {"extractor": "regex"}}
    extractors = [extraction.create_extractor(config) for _ in range(4)]
    assert all(e is extractors[0] for e in extractors)
    assert len(built) == 1, f"four factory calls rebuilt: {len(built)}"


async def test_factory_cache_serves_the_fallback_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N fallback runs with one config build the rung extractor once.

    The REAL factory and cache run here; only the heavy ``ml`` class is
    a stub, so the count is the honest build count of the ml rung.
    """
    import corpus_kb.extraction as extraction
    import corpus_kb.tools.ingest_extract as ingest_extract
    from corpus_kb.extraction import ExtractStats
    from corpus_kb.ontology import load_ontology
    from corpus_kb.utils.models import Chunk, Entity

    builds: list[str] = []
    ontology_path = (
        Path(__file__).resolve().parent.parent / "src" / "corpus_kb" / "config" / "ontology.yaml"
    )
    ontology = load_ontology(ontology_path)

    class _StubExtractor:
        extractor_id = "stub"

        def __init__(self, config: dict[str, Any], seeds: Any = None) -> None:
            builds.append("ml")

        def extract(
            self, chunks: list[Chunk], ont: Any, source_document_id: str
        ) -> tuple[list[Entity], list[Any], ExtractStats]:
            entity = Entity(name="X", entity_type="CONCEPT", source_type="text")
            return [entity], [], ExtractStats(backend="stub", kept_entities=1)

    monkeypatch.setattr(extraction, "MLExtractor", _StubExtractor)
    config: dict[str, Any] = {"extraction": {"backend": "ml"}}
    chunk = Chunk(document_id="doc-1", text="hello world", source_type="text")
    for _ in range(3):
        entities, _rel, extractor_id, _stats = await ingest_extract.extract_with_fallback(
            [chunk], ontology, "doc-1", config, pool=None
        )
        assert entities and extractor_id == "stub"
    assert builds == ["ml"], f"three runs rebuilt the ml rung: {builds}"
