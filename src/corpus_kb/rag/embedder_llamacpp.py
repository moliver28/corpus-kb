"""In-process GGUF embedder (``embedding.provider: "llamacpp"``).

The Wave 4 A/B (docs/research/perf-w4-llamacpp-reranker-repro.md)
measured p50 13.4 ms in-process against 128.7 ms through the Ollama
daemon on the dev box: same GGUF bytes, 9.6x, warm, CUDA. The default
provider stays ``"ollama"`` — the latency win alone does not move the
embedding default (the eval gate owns that flip; perf-program owner
ruling). This provider is opt-in.

Vector contract (matches the daemon path bit for bit on identical
input; cosine 0.999256 on the dev box):

- width equals the schema width (checked at load against
  ``embedding.dimensions``);
- queries carry ``QUERY_INSTRUCTION_PREFIX`` byte-exact when
  ``embedding.query_instruction`` is on; documents embed raw;
- the tokenizer appends the model EOS (qwen3-embedding pools the EOS
  position, and the GGUF carries ``tokenizer.ggml.add_eos_token``).

Missing runtime files raise ``ConfigError`` at build with the fix in
the message. An opt-in provider that cannot start must say so loudly,
not fall back silently.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, cast

from corpus_kb.errors import ConfigError

from .embedder import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    QUERY_INSTRUCTION_PREFIX,
    _int_or_default,
    _str_or_default,
)
from .embedder_llamacpp_ffi import LlamaGgufRuntime


def _embedding_block(config: dict[str, Any]) -> dict[str, Any]:
    block = config.get("embedding", {})
    return cast(dict[str, Any], block if isinstance(block, dict) else {})


def _resolve_paths(embedding: dict[str, Any]) -> tuple[str, str]:
    """Read the two runtime paths and demand both exist."""
    dll_dir = _str_or_default(embedding, "llamacpp_dll_dir", "")
    model_path = _str_or_default(embedding, "llamacpp_model_path", "")
    if not dll_dir:
        raise ConfigError(
            "embedding.llamacpp_dll_dir is empty. Fix: set it to the "
            "llama.cpp runtime directory (the install probe records the "
            "verdict in machine.json)."
        )
    if not model_path:
        raise ConfigError(
            "embedding.llamacpp_model_path is empty. Fix: set it to the "
            "embedding GGUF file for the configured model."
        )
    if not Path(dll_dir).is_dir():
        raise ConfigError(
            f"embedding.llamacpp_dll_dir {dll_dir!r} does not exist. Fix: "
            "point it at the llama.cpp runtime directory."
        )
    if not Path(model_path).is_file():
        raise ConfigError(
            f"embedding.llamacpp_model_path {model_path!r} does not exist. "
            "Fix: point it at the embedding GGUF file."
        )
    return dll_dir, model_path


class LlamaCppEmbedder:
    """GGUF embeddings served inside this process through llama.cpp."""

    def __init__(self, config: dict[str, Any]) -> None:
        embedding = _embedding_block(config)
        self.model = _str_or_default(embedding, "model", DEFAULT_EMBEDDING_MODEL)
        self.query_instruction = bool(embedding.get("query_instruction", True))
        self.dimensions = _int_or_default(embedding, "dimensions", DEFAULT_EMBEDDING_DIMENSIONS)
        dll_dir, model_path = _resolve_paths(embedding)
        self._runtime = LlamaGgufRuntime(dll_dir, model_path)
        # Width contract: a runtime width that differs from the schema
        # width cannot insert. Say so at build, not at first insert.
        if self._runtime.n_embd != self.dimensions:
            measured = self._runtime.n_embd
            self.close()
            raise ConfigError(
                f"llama.cpp model {self.model!r} emits {measured} dims but "
                f"embedding.dimensions is {self.dimensions}. Fix: use a "
                "GGUF whose width equals the schema width."
            )
        # Usage receipts (issue #198 shape) need a server token count the
        # local runtime does not produce; the key stays honestly absent.
        self.last_usage = None

    def _instruct(self, text: str) -> str:
        if not self.query_instruction:
            return text
        return QUERY_INSTRUCTION_PREFIX + text

    def embed(self, text: str) -> list[float]:
        """Return one vector for ``text`` (the query lane)."""
        return self._runtime.embed(self._instruct(text), add_eos=True)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per text (the ingest lane; documents embed raw)."""
        return [self._runtime.embed(text, add_eos=True) for text in texts]

    def embed_matryoshka(self, text: str, dim: int) -> list[float]:
        """Front-slice the vector to ``dim`` and L2 renormalize (U32)."""
        return _slice_renormalize(self.embed(text), dim)

    def embed_batch_matryoshka(self, texts: list[str], dim: int) -> list[list[float]]:
        """Front-slice a batch to ``dim`` with L2 renormalization."""
        return [_slice_renormalize(v, dim) for v in self.embed_batch(texts)]

    def close(self) -> None:
        """Release the model and context."""
        self._runtime.close()


def _slice_renormalize(vector: list[float], dim: int) -> list[float]:
    """Front-slice to ``dim`` and renormalize; a zero row stays zero."""
    sliced = vector[:dim]
    norm = math.sqrt(sum(value * value for value in sliced))
    if norm == 0.0:
        return sliced
    return [value / norm for value in sliced]


__all__ = ["LlamaCppEmbedder"]
