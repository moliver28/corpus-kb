"""Version-keyed span cache for the late-chunking document path (W2-c).

A late-chunking vector depends on the model, the window plan, the whole
document, and the chunk's span — so the cache key folds ALL of them into
one SHA256, and the SQL rows live in the ``late-chunking`` variant
namespace of ``EmbeddingCache``. Two guarantees fall out:

* a pooled-era entry can never serve a late-chunking config (different
  variant namespace, different key inputs), and the reverse holds;
* an unchanged document re-ingests with ZERO forward passes — the serve
  path rebuilds the span provenance from the pure planning math, so the
  honesty report of a served span matches a fresh run.

Degraded vectors (zero or empty) are never stored (``store_sync`` filters
them), so a cache hit is always a real model output.
"""

from __future__ import annotations

from corpus_kb.rag.embedder_cache import EmbeddingCache, sha256_key
from corpus_kb.rag.embedders.late_chunk_core import (
    LateChunkSpan,
    char_to_token_spans,
    plan_windows,
    windows_covering,
)


class SpanCache:
    """The late-chunking span tier over one ``EmbeddingCache``."""

    def __init__(
        self,
        cache: EmbeddingCache,
        hf_repo: str,
        window_tokens: int,
        stride_tokens: int,
    ) -> None:
        self._cache = cache
        self._hf_repo = hf_repo
        self._window_tokens = window_tokens
        self._stride_tokens = stride_tokens

    def keys(
        self, document_text: str, chunk_char_spans: list[tuple[int, int]], n_tokens: int
    ) -> list[str]:
        """One SHA256 key per chunk span over every fact the vector depends on."""
        prefix = f"{self._hf_repo}|{self._window_tokens}|{self._stride_tokens}|{n_tokens}"
        return [
            sha256_key(f"{prefix}|{len(document_text)}|{document_text}|{start}:{end}")
            for start, end in chunk_char_spans
        ]

    def serve(
        self,
        document_text: str,
        chunk_char_spans: list[tuple[int, int]],
        token_offsets: list[tuple[int, int]] | None,
        n_tokens: int,
    ) -> list[LateChunkSpan] | None:
        """All-spans cache hit: rebuild spans without one forward pass.

        ``None`` on any miss (the caller runs the fresh path and stores).
        ``windows_used`` comes from the pure covering count, so a served
        span reports what a fresh run would record.
        """
        keys = self.keys(document_text, chunk_char_spans, n_tokens)
        stored = self._cache.lookup_sync(keys)
        if len(stored) != len(keys):
            return None
        token_spans = char_to_token_spans(chunk_char_spans, token_offsets, len(document_text))
        windows = plan_windows(n_tokens, self._window_tokens, self._stride_tokens)
        return [
            LateChunkSpan(
                vector=stored[key],
                token_start=token_start,
                token_end=token_end,
                windows_used=windows_covering(token_start, token_end, windows),
            )
            for key, (token_start, token_end) in zip(keys, token_spans, strict=True)
        ]

    def store(
        self,
        document_text: str,
        chunk_char_spans: list[tuple[int, int]],
        spans: list[LateChunkSpan],
        n_tokens: int,
    ) -> None:
        """Persist real (non-degraded) span vectors for the next run."""
        keys = self.keys(document_text, chunk_char_spans, n_tokens)
        self._cache.store_sync(keys, [span.vector for span in spans])


__all__ = ["SpanCache"]
