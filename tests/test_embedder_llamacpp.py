"""LlamaCppEmbedder tests (offline; the FFI is faked, never loaded).

The in-process GGUF runtime (Wave 4 seam) must not touch llama.dll in
CI: these tests fake ``LlamaGgufRuntime`` and pin the config contract,
the byte-exact query prefix, the EOS flag, the width gate, and the
factory routing. The live numbers live in the Wave 4 A/B note
(docs/research/perf-w4-llamacpp-reranker-repro.md).
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from corpus_kb.errors import ConfigError
from corpus_kb.rag import embedder_factory
from corpus_kb.rag.embedder import QUERY_INSTRUCTION_PREFIX
from corpus_kb.rag.embedder_llamacpp import LlamaCppEmbedder

_DIMS = 4


class FakeRuntime:
    """Records calls; returns one deterministic vector per distinct text."""

    def __init__(self, dll_dir: str, model_path: str, ctx_tokens: int = 2048) -> None:
        self.n_embd = _DIMS
        self.calls: list[tuple[str, bool]] = []
        self.args = (dll_dir, model_path, ctx_tokens)

    def embed(self, text: str, add_eos: bool) -> list[float]:
        self.calls.append((text, add_eos))
        seed = float(len(text) % 7) + 1.0
        return [seed, seed * 2.0, seed * 3.0, seed * 4.0]

    def close(self) -> None:
        self.calls.append(("closed", False))


def _config(tmp_path: Any, **overrides: Any) -> dict[str, Any]:
    """Real directories: the build-time file checks touch the disk."""
    dll_dir = tmp_path / "llamacpp"
    dll_dir.mkdir(exist_ok=True)
    model = tmp_path / "qwen3-embedding-4b.gguf"
    model.write_bytes(b"gguf")
    block: dict[str, Any] = {
        "provider": "llamacpp",
        "model": "qwen3-embedding:4b",
        "dimensions": _DIMS,
        "llamacpp_dll_dir": str(dll_dir),
        "llamacpp_model_path": str(model),
        **overrides,
    }
    return {"embedding": block}


@pytest.fixture
def fake_runtime(monkeypatch: pytest.MonkeyPatch) -> type[FakeRuntime]:
    monkeypatch.setattr("corpus_kb.rag.embedder_llamacpp.LlamaGgufRuntime", FakeRuntime)
    return FakeRuntime


def test_missing_dll_dir_raises_with_fix(fake_runtime: type[FakeRuntime], tmp_path: Any) -> None:
    with pytest.raises(ConfigError, match="llamacpp_dll_dir"):
        LlamaCppEmbedder(_config(tmp_path, llamacpp_dll_dir=""))


def test_missing_model_path_raises_with_fix(fake_runtime: type[FakeRuntime], tmp_path: Any) -> None:
    with pytest.raises(ConfigError, match="llamacpp_model_path"):
        LlamaCppEmbedder(_config(tmp_path, llamacpp_model_path=""))


def test_absent_files_raise_at_build(fake_runtime: type[FakeRuntime], tmp_path: Any) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        LlamaCppEmbedder(_config(tmp_path, llamacpp_dll_dir=str(tmp_path / "absent")))


def test_factory_routes_llamacpp(fake_runtime: type[FakeRuntime], tmp_path: Any) -> None:
    embedder = embedder_factory.create_embedder(_config(tmp_path))
    assert isinstance(embedder, LlamaCppEmbedder)
    assert embedder.dimensions == _DIMS
    assert embedder.model == "qwen3-embedding:4b"
    embedder.close()


def test_query_lane_carries_the_byte_exact_prefix(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path))
    embedder.embed("my query")
    text, add_eos = embedder._runtime.calls[0]
    assert text == QUERY_INSTRUCTION_PREFIX + "my query"
    assert add_eos is True
    embedder.close()


def test_ingest_lane_embeds_raw_documents(fake_runtime: type[FakeRuntime], tmp_path: Any) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path))
    embedder.embed_batch(["doc one", "doc two"])
    assert [t for t, _ in embedder._runtime.calls[:2]] == ["doc one", "doc two"]
    assert all(eos for _, eos in embedder._runtime.calls[:2])
    embedder.close()


def test_instruction_gate_off_embeds_raw_queries(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path, query_instruction=False))
    embedder.embed("my query")
    text, _ = embedder._runtime.calls[0]
    assert text == "my query"
    embedder.close()


def test_width_mismatch_raises_and_closes(
    fake_runtime: type[FakeRuntime],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    original_close = FakeRuntime.close

    def spy_close(self: FakeRuntime) -> None:
        seen.append("closed")
        original_close(self)

    monkeypatch.setattr(FakeRuntime, "close", spy_close)
    with pytest.raises(ConfigError, match=f"emits {_DIMS} dims"):
        LlamaCppEmbedder(_config(tmp_path, dimensions=2560))
    assert seen == ["closed"]


def test_matryoshka_front_slice_renormalizes(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path))
    vector = embedder.embed_matryoshka("q", 2)
    assert len(vector) == 2
    norm = math.sqrt(sum(value * value for value in vector))
    assert norm == pytest.approx(1.0)
    embedder.close()


def test_unknown_provider_message_lists_llamacpp(
    fake_runtime: type[FakeRuntime],
) -> None:
    with pytest.raises(ConfigError, match="llamacpp"):
        embedder_factory.create_embedder({"embedding": {"provider": "bogus"}})


def test_missing_model_file_raises_even_with_real_dll_dir(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    with pytest.raises(ConfigError, match="llamacpp_model_path"):
        LlamaCppEmbedder(_config(tmp_path, llamacpp_model_path=str(tmp_path / "absent.gguf")))


def test_embed_batch_matryoshka_slices_whole_batches(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path))
    vectors = embedder.embed_batch_matryoshka(["a", "bb"], 2)
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == 2
        norm = math.sqrt(sum(value * value for value in vector))
        assert norm == pytest.approx(1.0)
    embedder.close()


def test_slice_renormalize_zero_row_stays_zero(
    fake_runtime: type[FakeRuntime], tmp_path: Any
) -> None:
    embedder = LlamaCppEmbedder(_config(tmp_path))
    embedder._runtime.embed = lambda text, add_eos: [0.0, 0.0, 0.0, 0.0]  # type: ignore[method-assign]
    vector = embedder.embed_matryoshka("q", 3)
    assert vector == [0.0, 0.0, 0.0]
    embedder.close()
