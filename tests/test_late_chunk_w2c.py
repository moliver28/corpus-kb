"""W2-c tests: model tie, torch pooling, cache versioning, device, F5(e) gate.

The offline half always runs (CI has no latechunk extra): the per-model
profile table, the cache-variant isolation, the SpanCache serve/store
math, and the construct-BEFORE-download dimension gate. The torch half
(skip-guarded on the extra) asserts the pooling twin equals the pure
reference within 1e-6 and the device ladder resolves honestly.
"""

from __future__ import annotations

from typing import Any

import pytest

from corpus_kb.errors import ConfigError
from corpus_kb.rag import embedder_selection
from corpus_kb.rag.embedder_cache import SCHEMA_EMBEDDING_WIDTH, EmbeddingCache
from corpus_kb.rag.embedder_selection import (
    LATE_CHUNKING_MODE,
    POOLED_MODE,
    select_ingest_embedder,
)
from corpus_kb.rag.embedders.late_chunk import is_latechunk_installed
from corpus_kb.rag.embedders.late_chunk_cache import SpanCache
from corpus_kb.rag.embedders.late_chunk_core import (
    LateChunkSpan,
    char_to_token_spans,
    merge_poolings,
    plan_windows,
    pool_token_rows,
    windows_covering,
)
from corpus_kb.rag.embedders.late_chunk_models import (
    LATE_CHUNK_MODEL_PROFILES,
    late_chunk_dimensions,
    resolve_late_chunk_profile,
)

pytestmark = [pytest.mark.ollama]

_DIM = SCHEMA_EMBEDDING_WIDTH

torch_missing = pytest.mark.skipif(
    not is_latechunk_installed(), reason="latechunk extra not installed (CI never installs it)"
)


# ============================================================================
# Per-model profiles: the late-chunk model IS embedding.model (no new key)
# ============================================================================


def test_shipped_default_resolves_to_4b_hf_twin_at_2560():
    profile = resolve_late_chunk_profile("qwen3-embedding:4b")
    assert profile.hf_repo == "Qwen/Qwen3-Embedding-4B"
    assert profile.dimensions == 2560
    assert profile.window_tokens == 4096
    assert profile.stride_tokens == 512


def test_window_plans_scale_down_with_model_size():
    small = resolve_late_chunk_profile("qwen3-embedding:0.6b")
    large = resolve_late_chunk_profile("qwen3-embedding:8b-q8_0")
    assert small.window_tokens == 16_384 and small.stride_tokens == 2_048
    assert large.window_tokens == 2_048 and large.stride_tokens == 256
    for profile in LATE_CHUNK_MODEL_PROFILES:
        assert profile.stride_tokens * 8 == profile.window_tokens, profile.embedding_model
        assert profile.window_tokens <= 16_384


def test_profile_resolves_by_hf_repo_id_too():
    assert resolve_late_chunk_profile("Qwen/Qwen3-Embedding-0.6B").embedding_model == (
        "qwen3-embedding:0.6b"
    )


def test_unknown_model_raises_and_predicts_none():
    with pytest.raises(ConfigError, match="no late-chunking model profile"):
        resolve_late_chunk_profile("qwen3-embedding:9b")
    assert late_chunk_dimensions("nomic-embed-text") is None
    assert late_chunk_dimensions("qwen3-embedding:4b") == 2560


# ============================================================================
# EmbeddingCache variant namespace: pooled-era rows never cross modes
# ============================================================================


class _FakePgGateway:
    """In-memory Postgres-shaped gateway: stores halfvec text literals."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, str]] = {}

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, str]]:
        keys, model = args
        return [
            {"sha256": key, "vector": vector}
            for key, (vector, row_model) in self.rows.items()
            if key in keys and row_model == model
        ]

    async def executemany(self, query: str, args: Any) -> None:
        for key, model, vector in args:
            self.rows.setdefault(key, (vector, model))


async def test_cache_variant_flips_never_cross_serve():
    gateway = _FakePgGateway()
    late = EmbeddingCache(gateway, "m", _DIM, variant="late-chunking")
    await late.store(["k"], [[0.25] * _DIM])
    pooled = EmbeddingCache(gateway, "m", _DIM)
    assert await pooled.lookup(["k"]) == {}


async def test_cache_variant_isolation_both_directions():
    gateway = _FakePgGateway()
    pooled = EmbeddingCache(gateway, "qwen3-embedding:4b", _DIM)
    late = EmbeddingCache(gateway, "qwen3-embedding:4b", _DIM, variant=LATE_CHUNKING_MODE)
    vector = [0.5] * _DIM

    await pooled.store(["pooled-era text"], [vector])
    stored_model = gateway.rows["pooled-era text"][1]
    assert stored_model == "qwen3-embedding:4b", "pooled rows keep the bare model value"

    assert await late.lookup(["pooled-era text"]) == {}, (
        "late config must not serve a pooled-era row"
    )
    await late.store(["late-era text"], [vector])
    assert gateway.rows["late-era text"][1].endswith("|late-chunking")
    assert await late.lookup(["late-era text"]) == {"late-era text": vector}
    assert await pooled.lookup(["late-era text"]) == {}, (
        "pooled config must not serve a late-chunking-era row"
    )
    # A third cache with the DEFAULT variant keeps reading pooled-era rows.
    fresh_pooled = EmbeddingCache(gateway, "qwen3-embedding:4b", _DIM)
    assert await fresh_pooled.lookup(["pooled-era text"]) == {"pooled-era text": vector}


# ============================================================================
# SpanCache: version-keyed reuse with zero forwards on an unchanged document
# ============================================================================


class _RecordingCache:
    """Lookup/store counter — the forward-skip proof needs the counts."""

    def __init__(self, stored: dict[str, list[float]] | None = None) -> None:
        self.stored: dict[str, list[float]] = stored if stored is not None else {}
        self.lookups = 0
        self.stores = 0

    def lookup_sync(self, keys: list[str]) -> dict[str, list[float]]:
        self.lookups += 1
        return {key: self.stored[key] for key in keys if key in self.stored}

    def store_sync(self, keys: list[str], vectors: list[list[float]]) -> None:
        self.stores += 1
        for key, vector in zip(keys, vectors, strict=True):
            if any(component != 0.0 for component in vector):
                self.stored[key] = vector


def _span_cache() -> SpanCache:
    return SpanCache(_RecordingCache(), "Qwen/Qwen3-Embedding-4B", 16, 4)


def test_span_cache_keys_fold_every_vector_input():
    cache = _span_cache()
    doc = "same"
    keys_a = cache.keys(doc, [(0, 4)], 2)
    keys_b = cache.keys(doc, [(0, 4)], 2)
    assert keys_a == keys_b, "identical inputs hash identically"
    assert keys_a != cache.keys("other", [(0, 4)], 2)
    assert keys_a != cache.keys(doc, [(0, 5)], 2)
    other_model = SpanCache(_RecordingCache(), "Qwen/Qwen3-Embedding-0.6B", 16, 4)
    assert other_model.keys(doc, [(0, 4)], 2) != keys_a
    other_window = SpanCache(_RecordingCache(), "Qwen/Qwen3-Embedding-4B", 8, 2)
    assert other_window.keys(doc, [(0, 4)], 2) != keys_a


def test_span_cache_serve_hit_rebuilds_provenance_and_miss_returns_none():
    cache = _span_cache()
    doc = "alpha beta gamma delta"
    spans = [(0, 10), (11, 22)]
    n_tokens = char_to_token_spans(spans, None, len(doc))[-1][1]
    keys = cache.keys(doc, spans, n_tokens)
    vectors = [[1.0, 0.0], [0.0, 1.0]]
    cache._cache.stored.update(dict(zip(keys, vectors, strict=True)))

    served = cache.serve(doc, spans, None, n_tokens)
    assert served is not None
    assert [span.vector for span in served] == vectors
    token_spans = char_to_token_spans(spans, None, len(doc))
    assert (served[0].token_start, served[0].token_end) == token_spans[0]
    assert all(span.windows_used == 1 for span in served), "single-window doc"

    miss = cache.serve(doc, [(0, 4)], None, n_tokens)
    assert miss is None, "a partial hit is no hit"


def test_span_cache_store_skips_degraded_vectors():
    cache = _span_cache()
    doc, spans, n_tokens = "doc", [(0, 4)], 1
    real = LateChunkSpan(vector=[1.0, 0.0], token_start=0, token_end=1, windows_used=1)
    zero = LateChunkSpan(vector=[0.0, 0.0], token_start=0, token_end=1, windows_used=1)
    cache.store(doc, [spans[0], (4, 8)], [real, zero], n_tokens)
    assert len(cache._cache.stored) == 1, "all-zero (degraded) vectors are never stored"


def test_plan_windows_covering_matches_multi_window_reality():
    windows = plan_windows(40, 10, 3)
    assert windows_covering(0, 5, windows) == 1
    assert windows_covering(8, 14, windows) == 2, "stride-overlap span sees two windows"
    assert windows_covering(0, 5, []) == 0, "no windows at all"


# ============================================================================
# Selection: the dimension gate runs BEFORE the constructor (F5(e), E5)
# ============================================================================


def _config(model: str, dimensions: int) -> dict[str, Any]:
    return {"embedding": {"model": model, "dimensions": dimensions, "provider": "pgml"}}


def test_dimension_gate_refuses_before_any_download(monkeypatch: pytest.MonkeyPatch):
    """4B outputs 2560; a 1024 config must refuse with zero construction."""
    monkeypatch.setattr(embedder_selection, "is_latechunk_installed", lambda: True)

    def _never() -> object:
        raise AssertionError("the constructor must not run before the dimension gate")

    plan = select_ingest_embedder(_config("qwen3-embedding:4b", 1024), late_chunk_factory=_never)
    assert plan.mode == POOLED_MODE
    assert plan.spans_provider is None
    assert plan.note is not None
    assert "2560" in plan.note and "1024" in plan.note


def test_dimension_gate_passes_at_the_shipped_width(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(embedder_selection, "is_latechunk_installed", lambda: True)

    class _Stub:
        dimensions = 2560

        def embed_document_chunks(self, document_text: str, spans: list[tuple[int, int]]):
            raise AssertionError("not called during selection")

    plan = select_ingest_embedder(_config("qwen3-embedding:4b", 2560), late_chunk_factory=_Stub)
    assert plan.mode == LATE_CHUNKING_MODE
    assert plan.embedder.dimensions == 2560


def test_unknown_model_falls_to_construct_then_check(monkeypatch: pytest.MonkeyPatch):
    """No profile prediction -> the post-construction width check still guards."""
    monkeypatch.setattr(embedder_selection, "is_latechunk_installed", lambda: True)

    class _Wide:
        dimensions = 1024

    plan = select_ingest_embedder(
        _config("qwen3-embedding:experimental", 8), late_chunk_factory=_Wide
    )
    assert plan.mode == POOLED_MODE
    assert plan.note is not None
    assert "set embedding.dimensions to 1024" in plan.note


# ============================================================================
# Torch twin: pooling equality vs the pure reference (fixture, 1e-6)
# ============================================================================


@torch_missing
def test_torch_pooling_matches_pure_reference():
    import torch

    from corpus_kb.rag.embedders.pooling import merge_span_poolings, pool_window_span

    rows = [[((token * 7 + dim) % 13) / 2.0 for dim in range(8)] for token in range(16)]
    states = torch.tensor(rows)
    torch_vec = merge_span_poolings([pool_window_span(states, 2, 10)])
    pure_vec = pool_token_rows(rows, 2, 10)
    assert torch_vec == pytest.approx(pure_vec, rel=1e-6, abs=1e-9)


@torch_missing
def test_torch_multi_window_merge_matches_unit_then_mean():
    import torch

    from corpus_kb.rag.embedders.pooling import merge_span_poolings, pool_window_span

    rows = [[float((token + dim) % 5) + 1.0 for dim in range(6)] for token in range(12)]
    states = torch.tensor(rows)
    pools_t = [pool_window_span(states, 0, 8), pool_window_span(states, 5, 12)]
    torch_vec = merge_span_poolings(pools_t)
    pools_p = [pool_token_rows(rows, 0, 8), pool_token_rows(rows, 5, 12)]
    pure_vec = merge_poolings(pools_p)
    assert torch_vec == pytest.approx(pure_vec, rel=1e-6, abs=1e-9)


@torch_missing
def test_torch_pooling_zero_vector_contract():
    import torch

    from corpus_kb.rag.embedders.pooling import merge_span_poolings, pool_window_span

    states = torch.zeros(4, 3)
    assert merge_span_poolings([pool_window_span(states, 0, 4)]) == [0.0, 0.0, 0.0]
    assert merge_span_poolings([]) == []


@torch_missing
def test_window_states_view_carries_true_seq_len():
    import torch

    from corpus_kb.rag.embedders.pooling import as_window_states

    hidden = torch.ones(1, 7, 3)
    states = as_window_states(hidden, 5)
    assert len(states) == 5
    picked = states[1:3]
    assert len(picked) == 2


# ============================================================================
# Device ladder: cuda -> mps (darwin-arm64 only) -> cpu fallback
# ============================================================================


# ============================================================================
# Device ladder: cuda -> mps (darwin-arm64 only) -> cpu fallback.
# Protocol fakes stand in for torch, so these RUN in the extras-less CI half.
# ============================================================================


class _FakeCuda:
    """CudaModule double: one availability flag."""

    def __init__(self, available: bool) -> None:
        self._available = available

    def is_available(self) -> bool:
        return self._available


class _FakeMps:
    """MpsModule double: one availability flag."""

    def __init__(self, available: bool) -> None:
        self._available = available

    def is_available(self) -> bool:
        return self._available


class _FakeBackends:
    """BackendsModule double: the mps surface under torch.backends."""

    def __init__(self, available: bool) -> None:
        self.mps = _FakeMps(available)


class _FakeTorch:
    """TorchModule double: cuda + backends, no no_grad (the ladder needs none)."""

    def __init__(self, cuda: bool, mps: bool) -> None:
        self.cuda = _FakeCuda(cuda)
        self.backends = _FakeBackends(mps)


def _patch_ladder(monkeypatch: pytest.MonkeyPatch, cuda: bool, mps: bool) -> None:
    from corpus_kb.rag.embedders import pooling

    monkeypatch.setattr(pooling, "import_torch", lambda: _FakeTorch(cuda, mps))


def test_device_ladder_cuda_wins_where_present(monkeypatch: pytest.MonkeyPatch):
    from corpus_kb.rag.embedders.pooling import select_device

    _patch_ladder(monkeypatch, cuda=True, mps=True)
    assert select_device() == "cuda"


def test_device_ladder_mps_on_darwin_arm64(monkeypatch: pytest.MonkeyPatch):
    import platform
    import sys

    from corpus_kb.rag.embedders.pooling import select_device

    _patch_ladder(monkeypatch, cuda=False, mps=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert select_device() == "mps"


def test_device_ladder_mps_refused_off_darwin(monkeypatch: pytest.MonkeyPatch):
    """mps availability counts only on Apple silicon: windows/linux stay cpu."""
    import platform
    import sys

    from corpus_kb.rag.embedders.pooling import select_device

    _patch_ladder(monkeypatch, cuda=False, mps=True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform, "machine", lambda: "amd64")
    assert select_device() == "cpu"


def test_device_ladder_mps_refused_on_darwin_x86(monkeypatch: pytest.MonkeyPatch):
    import platform
    import sys

    from corpus_kb.rag.embedders.pooling import select_device

    _patch_ladder(monkeypatch, cuda=False, mps=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert select_device() == "cpu"


def test_device_ladder_cpu_honest_fallback(monkeypatch: pytest.MonkeyPatch):
    from corpus_kb.rag.embedders.pooling import select_device

    _patch_ladder(monkeypatch, cuda=False, mps=False)
    assert select_device() == "cpu"
