"""Pure core of late chunking (no torch / transformers imports).

Plain Python data in, plain Python data out, so the windowing /
char-span mapping / pooling-orchestration math is testable WITHOUT the
heavy ``latechunk`` stack. ``late_chunk.LateChunkEmbedder`` delegates the
document path to :func:`build_document_chunk_vectors` and owns the
torch/transformers side. The pooling math moved to ``pooling.py`` (W2-c
split); this module re-exports it so ``late_chunk_core.pool_token_rows``
keeps resolving. Every chunk vector mean-pools token states that saw the
WHOLE document (or the covering window(s)) — context leaks in — with the
shared L2-normalize + zero-vector no-op boundary contract.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sized
from dataclasses import dataclass
from typing import TypeVar, cast

from corpus_kb.rag.embedder import assert_unit_or_zero
from corpus_kb.rag.embedders.pooling import merge_poolings, pool_span, pool_token_rows

# qwen3-embedding serves 32k tokens; 16384-token windows with 2048-token
# stride overlap keep every forward well inside context while capping
# recompute. These stay the GENERIC fallbacks; the per-model plans live in
# late_chunk_models (W2-c) and LateChunkEmbedder resolves them by model.
DEFAULT_WINDOW_TOKENS = 16_384
DEFAULT_STRIDE_TOKENS = 2_048

# chars/4 approximation when the tokenizer cannot serve offset mappings
# (slow tokenizers); used consistently for mapping AND window text slicing.
CHARS_PER_TOKEN = 4

# v5 5.3 (research path): Qwen3-Embedding accepts 32k tokens; keep a safety
# margin under it. Turn-boundary macro-windows stay under this bound.
MAX_MACRO_TOKENS = 30_000
MACRO_OVERLAP_RATIO = 0.1

WindowStates = TypeVar("WindowStates", bound=Sized)
SpanPool = TypeVar("SpanPool")


@dataclass(frozen=True)
class LateChunkSpan:
    """One chunk's late-chunking vector plus provenance for honesty reports."""

    vector: list[float]
    token_start: int
    token_end: int
    windows_used: int


@dataclass(frozen=True)
class SpanVectors:
    """The three retrieval views of one exchange, from one forward pass."""

    question: list[float]
    qa: list[float]
    answer: list[float]


def macro_windows(turn_tokens: list[int]) -> list[tuple[int, int]]:
    """Turn-boundary macro-split (v5 5.3, research path).

    Greedy windows of at most MAX_MACRO_TOKENS tokens (an oversized turn
    truncates at encode time); consecutive windows overlap ~10% of turns.
    Returns half-open (lo, hi) turn-index ranges.
    """
    n = len(turn_tokens)
    if n == 0:
        return []
    windows: list[tuple[int, int]] = []
    lo = 0
    while lo < n:
        total = 0
        hi = lo
        while hi < n and (hi == lo or total + turn_tokens[hi] <= MAX_MACRO_TOKENS):
            total += turn_tokens[hi]
            hi += 1
        windows.append((lo, hi))
        if hi >= n:
            break
        overlap = min(max(1, round((hi - lo) * MACRO_OVERLAP_RATIO)), hi - lo - 1)
        lo = hi - overlap
    return windows


def plan_windows(n_tokens: int, window: int, stride: int) -> list[tuple[int, int]]:
    """Sliding windows of <= ``window`` tokens covering [0, n_tokens).

    Consecutive windows overlap by ``stride`` tokens; a document that fits
    takes the single-window fast path. Returns half-open ranges.
    """
    if n_tokens <= 0:
        return []
    window = max(1, window)
    stride = max(1, min(stride, window))
    if n_tokens <= window:
        return [(0, n_tokens)]
    windows: list[tuple[int, int]] = []
    lo = 0
    while lo < n_tokens:
        hi = min(lo + window, n_tokens)
        windows.append((lo, hi))
        if hi >= n_tokens:
            break
        lo = hi - stride
    return windows


def windows_covering(token_start: int, token_end: int, windows: list[tuple[int, int]]) -> int:
    """How many planned windows overlap a token span (span-past-all counts 1)."""
    n = sum(1 for w_lo, w_hi in windows if token_start < w_hi and token_end > w_lo)
    return n if n else (1 if windows else 0)


def char_to_token_spans(
    char_spans: list[tuple[int, int]],
    token_offsets: list[tuple[int, int]] | None,
    text_length: int,
) -> list[tuple[int, int]]:
    """Map half-open char spans to half-open token spans.

    With ``token_offsets`` (from the ONE full-document tokenization) the
    mapping is precise: a chunk spans every token overlapping its char
    range. Without them the chars/4 heuristic applies consistently. Spans
    clamp into the document; empty spans widen to one character.
    """
    if not token_offsets:
        return [
            (max(0, start // CHARS_PER_TOKEN), max(0, end // CHARS_PER_TOKEN))
            for start, end in char_spans
        ]
    ends = [offset[1] for offset in token_offsets]
    starts = [offset[0] for offset in token_offsets]
    spans: list[tuple[int, int]] = []
    for raw_start, raw_end in char_spans:
        cs = max(0, min(raw_start, text_length))
        ce = max(0, min(raw_end, text_length))
        if ce <= cs:
            ce = min(cs + 1, text_length)
            if ce <= cs:
                cs, ce = max(0, text_length - 1), text_length
        # First token ending after cs / last token starting before ce.
        first = bisect_right(ends, cs)
        last = bisect_left(starts, ce) - 1
        if last < first:
            last = first
        spans.append((first, min(last + 1, len(token_offsets))))
    return spans


def window_text(
    document_text: str, token_offsets: list[tuple[int, int]] | None, lo: int, hi: int
) -> str:
    """The document substring covering tokens [lo, hi) of the window plan."""
    if token_offsets and lo < len(token_offsets):
        start_char = token_offsets[lo][0]
        end_char = token_offsets[min(hi, len(token_offsets)) - 1][1]
        return document_text[start_char:end_char]
    return document_text[lo * CHARS_PER_TOKEN : hi * CHARS_PER_TOKEN]


def build_document_chunk_vectors(
    *,
    document_text: str,
    chunk_char_spans: list[tuple[int, int]],
    n_tokens: int,
    token_offsets: list[tuple[int, int]] | None,
    window_forward: Callable[[str], WindowStates],
    pool_span_fn: Callable[[WindowStates, int, int], SpanPool] | None = None,
    merge_poolings_fn: Callable[[list[SpanPool]], list[float]] | None = None,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    stride_tokens: int = DEFAULT_STRIDE_TOKENS,
    special_prefix_tokens: int = 1,
) -> list[LateChunkSpan]:
    """Late-chunk a whole document: map spans, forward windows, pool spans.

    ``window_forward`` turns a window's text into its token states (rows
    for the pure path, a torch view for the hot path — the pool callables
    must match the state type; the defaults are the pure row poolers).
    Each chunk span pools from EVERY window covering it; ``windows_used``
    records how many contributed.
    """
    pool_fn = pool_span_fn or cast("Callable[[WindowStates, int, int], SpanPool]", pool_token_rows)
    merge_fn = merge_poolings_fn or cast("Callable[[list[SpanPool]], list[float]]", merge_poolings)
    if not chunk_char_spans:
        return []
    token_spans = char_to_token_spans(chunk_char_spans, token_offsets, len(document_text))
    windows = plan_windows(n_tokens, window_tokens, stride_tokens)
    if not windows:
        # Zero-token document: nothing to forward — emit the degraded marker
        # (empty vectors pass the zero-vector no-op contract) instead of
        # inventing a window.
        return [
            LateChunkSpan(vector=[], token_start=s, token_end=e, windows_used=0)
            for s, e in token_spans
        ]
    states_per_window: list[WindowStates] = [
        window_forward(window_text(document_text, token_offsets, lo, hi)) for lo, hi in windows
    ]
    results: list[LateChunkSpan] = []
    for token_start, token_end in token_spans:
        pools: list[SpanPool] = []
        for (w_lo, w_hi), states in zip(windows, states_per_window, strict=True):
            if token_start >= w_hi or token_end <= w_lo:
                continue
            local_start = max(token_start, w_lo) - w_lo + special_prefix_tokens
            local_end = min(token_end, w_hi) - w_lo + special_prefix_tokens
            pools.append(pool_fn(states, local_start, local_end))
        if not pools:
            # Span past every (truncated) window: pool the final token of the
            # last window — same honest clamp as pool_span past truncation.
            rows = states_per_window[-1]
            pools.append(pool_fn(rows, len(rows) - 1, len(rows)))
        vector = merge_fn(pools)
        assert_unit_or_zero(vector)
        results.append(
            LateChunkSpan(
                vector=vector,
                token_start=token_start,
                token_end=token_end,
                windows_used=len(pools),
            )
        )
    return results


__all__ = [
    "CHARS_PER_TOKEN",
    "DEFAULT_STRIDE_TOKENS",
    "DEFAULT_WINDOW_TOKENS",
    "MAX_MACRO_TOKENS",
    "LateChunkSpan",
    "SpanVectors",
    "build_document_chunk_vectors",
    "char_to_token_spans",
    "macro_windows",
    "merge_poolings",
    "plan_windows",
    "pool_span",
    "pool_token_rows",
    "window_text",
    "windows_covering",
]
