"""Late-chunking embedder (todo 13, v5 5.3; W2-c ships the default activation).

Late chunking embeds a whole document in ONE forward pass and pools
token-level hidden states over each chunk's span — instead of pooling each
chunk separately (naive). One pass over an exchange yields all three
retrieval views: the answer span, the QA span, and the question span.

* Model: the CONFIGURED ``embedding.model`` (one source of truth — no
  hardcoded default). The HF twin, the output width, and the sliding-window
  plan derive per model in ``late_chunk_models``; the shipped
  ``qwen3-embedding:4b`` resolves to ``Qwen/Qwen3-Embedding-4B`` @ 2560
  with 4096-token windows and 512-token stride (16k windows are infeasible
  for 4B on 8-16GB machines).
* Sources >32k tokens are macro-split at TURN boundaries with ~10% turn
  overlap before the per-window forward passes.
* Pooling stays in torch until AFTER the span mean: each chunk pays one
  vector ``.tolist()`` on its pooled result; the matrix never becomes
  Python floats (``pooling.py``; per-window norm readbacks are scalar
  syncs). Device: CUDA where present, MPS on
  darwin-arm64, CPU the honest fallback.
* Cache: the optional SQL tier (``SpanCache`` over ``EmbeddingCache``),
  keyed per model, window plan, document, and span, in the late-chunking
  variant namespace — pooled-era entries never serve late-chunk configs
  and vice versa; an unchanged document re-ingests without new forwards.
* Loaded via the optional latechunk stack (sentence-transformers /
  transformers / torch) behind the typed shim — Ollama's endpoint only
  returns pooled vectors and cannot serve token states. The pooled
  sentence-transformers arm loads lazily: the ingest path runs on the
  single AutoModel instance.
* Every emitted vector is L2-normalized at this boundary with the shared
  zero-vector no-op contract (degraded runs pass through, house fallback).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from corpus_kb.rag.embedder import assert_unit_or_zero, instruct, l2_normalize
from corpus_kb.rag.embedders._latechunk_types import (
    STModelLike,
    import_sentence_transformers,
    import_torch,
    import_transformers,
)
from corpus_kb.rag.embedders.late_chunk_cache import SpanCache
from corpus_kb.rag.embedders.late_chunk_core import (
    MAX_MACRO_TOKENS,
    LateChunkSpan,
    SpanVectors,
    build_document_chunk_vectors,
    macro_windows,
    pool_span,
)
from corpus_kb.rag.embedders.late_chunk_document import DocumentEncoder
from corpus_kb.rag.embedders.late_chunk_models import resolve_late_chunk_profile
from corpus_kb.rag.embedders.pooling import merge_span_poolings, pool_window_span, select_device

if TYPE_CHECKING:
    from corpus_kb.rag.embedder_cache import EmbeddingCache

logger = logging.getLogger(__name__)

# Re-exports (stable public import path): the pure math lives in
# late_chunk_core / pooling so it stays testable without the heavy stack.
__all__ = [
    "MAX_MACRO_TOKENS",
    "LateChunkEmbedder",
    "LateChunkSpan",
    "SpanVectors",
    "is_latechunk_installed",
    "macro_windows",
    "pool_span",
]


class LateChunkEmbedder:
    """Embedder Protocol backend pooling spans from one forward pass."""

    dimensions: int = 0

    def __init__(
        self,
        model_name: str,
        device: str | None = None,
        window_tokens: int | None = None,
        stride_tokens: int | None = None,
        cache: EmbeddingCache | None = None,
    ) -> None:
        transformers = import_transformers()
        st_module = import_sentence_transformers()
        torch_module = import_torch()
        profile = resolve_late_chunk_profile(model_name)
        self.model = profile.embedding_model
        self.hf_repo = profile.hf_repo
        self.dimensions = profile.dimensions
        self.window_tokens = window_tokens if window_tokens else profile.window_tokens
        self.stride_tokens = stride_tokens if stride_tokens else profile.stride_tokens
        self.device = device if device else select_device()
        self._st_module = st_module
        self._pooled: STModelLike | None = None
        self._spans: SpanCache | None = (
            SpanCache(cache, self.hf_repo, self.window_tokens, self.stride_tokens)
            if cache is not None
            else None
        )
        self._tokenizer = transformers.AutoTokenizer.from_pretrained(self.hf_repo)
        # train(False) is nn.Module's eval-mode switch (dropout off).
        encoder = transformers.AutoModel.from_pretrained(self.hf_repo).train(False).to(self.device)
        self._doc = DocumentEncoder(self._tokenizer, encoder, torch_module, self.device)

    @property
    def forward_calls(self) -> int:
        """Forward passes this embedder has run (bench + honesty reports)."""
        return self._doc.forward_calls

    @forward_calls.setter
    def forward_calls(self, value: int) -> None:
        self._doc.forward_calls = value

    def embed_spans(self, turns: list[str], spans: list[tuple[int, int]]) -> list[list[float]]:
        """Pool per-span vectors from forward passes over macro-windows.

        ``turns`` are document turns in order; ``spans`` are half-open
        (lo, hi) TURN-index ranges (one exchange typically contributes the
        question span, the QA span, and the answer span). Each span is
        assigned to the FIRST macro-window containing its start turn; a
        span crossing a window boundary is pooled up to that window's end.
        """
        if not spans:
            return []
        counts = [self._doc.count_tokens(t) for t in turns]
        results: list[list[float] | None] = [None] * len(spans)
        for w_lo, w_hi in macro_windows(counts):
            window_turns = turns[w_lo:w_hi]
            offsets = [1]
            for count in counts[w_lo:w_hi]:
                offsets.append(offsets[-1] + count + 1)
            hidden, seq_len = self._doc.forward_hidden("\n".join(window_turns))
            for si, (lo, hi) in enumerate(spans):
                if results[si] is not None or lo < w_lo or lo >= w_hi:
                    continue
                start = offsets[lo - w_lo]
                end = offsets[min(hi, w_hi) - w_lo] - 1
                results[si] = pool_span(hidden, start, end, seq_len)
        vectors = [vec for vec in results if vec is not None]
        assert len(vectors) == len(spans), "every span must pool exactly once"
        for vec in vectors:
            assert_unit_or_zero(vec)
        return vectors

    def embed_exchange(self, question: str, answer: str) -> SpanVectors:
        """One forward pass -> 3 vectors (answer span / QA span / question span)."""
        vectors = self.embed_spans([question, answer], [(0, 1), (0, 2), (1, 2)])
        return SpanVectors(question=vectors[0], qa=vectors[1], answer=vectors[2])

    def embed_document_chunks(
        self, document_text: str, chunk_char_spans: list[tuple[int, int]]
    ) -> list[LateChunkSpan]:
        """Late-chunk a document: one tokenization, per-window forwards, span pooling.

        The document is tokenized ONCE for char->token span mapping, then
        every chunk vector pools token states that saw the whole document
        (or the sliding window(s) covering its span; a chunk covered by >1
        window gets the mean of its per-window poolings). With a cache
        attached, an unchanged document is served with no forwards.
        """
        if not chunk_char_spans:
            return []
        token_offsets, n_tokens = self._doc.tokenize_document(document_text)
        if self._spans is not None:
            served = self._spans.serve(document_text, chunk_char_spans, token_offsets, n_tokens)
            if served is not None:
                return served
        spans = build_document_chunk_vectors(
            document_text=document_text,
            chunk_char_spans=chunk_char_spans,
            n_tokens=n_tokens,
            token_offsets=token_offsets,
            window_forward=self._doc.forward_window,
            pool_span_fn=pool_window_span,
            merge_poolings_fn=merge_span_poolings,
            window_tokens=self.window_tokens,
            stride_tokens=self.stride_tokens,
        )
        if self._spans is not None:
            self._spans.store(document_text, chunk_char_spans, spans, n_tokens)
        return spans

    def encode_pooled(self, texts: list[str]) -> list[list[float]]:
        """Naive pooled embeddings via sentence-transformers (G1 arm b / queries)."""
        pooled = self._pooled_embedder
        raw = pooled.encode(texts, batch_size=8, normalize_embeddings=True, show_progress_bar=False)
        return [l2_normalize(row) for row in raw.tolist()]

    @property
    def _pooled_embedder(self) -> STModelLike:
        """The sentence-transformers pooled arm, loaded on first use.

        The ingest path never pools per chunk, so the arm (a second full
        model instance) loads only when the research/G1 path asks for
        pooled encodes.
        """
        if self._pooled is None:
            self._pooled = self._st_module.SentenceTransformer(self.hf_repo, device=self.device)
        return self._pooled

    def embed(self, text: str) -> list[float]:
        """Embedder Protocol: the whole text is one span."""
        return self.embed_spans([text], [(0, 1)])[0]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Embedder Protocol: independent per-text spans."""
        return [self.embed(text) for text in texts]

    def instruct(self, text: str) -> str:
        """Return the query-side instructed text (see rag.embedder.instruct)."""
        return instruct(text)


def is_latechunk_installed() -> bool:
    """True when the optional latechunk stack actually imports (smoke/skip gates)."""
    import importlib

    try:
        importlib.import_module("sentence_transformers")
    except Exception:
        # Absent extra, or a half-installed stack (e.g. torch missing) that
        # find_spec alone would wrongly report as usable.
        return False
    return True
