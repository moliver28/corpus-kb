"""Span pooling for late chunking: pure reference math + torch twin (W2-c).

The pure functions (``pool_token_rows`` / ``merge_poolings`` / ``pool_span``)
are the reference math: they run on plain Python rows, are testable without
the ``latechunk`` stack, and are the baseline the torch twin is asserted
against. The torch functions (``pool_window_span`` /
``merge_span_poolings``) are the document hot path: the mean runs on the
tensor INSIDE the forward pass's device, and each chunk pays exactly ONE
vector ``.tolist()`` after the merge — the seq_len x hidden matrix
never becomes Python floats. (``_unit`` adds one SCALAR norm readback per
covering window; see ``pool_window_span``.) Per-window pooling normalizes in torch first, so the
multi-window merge keeps the exact unit-then-mean semantics of the pure
reference. ``select_device`` picks CUDA where present, MPS on darwin-arm64,
and CPU as the honest fallback.
"""

from __future__ import annotations

import platform
import sys
from typing import Protocol, cast, runtime_checkable

from corpus_kb.rag.embedder import assert_unit_or_zero, l2_normalize
from corpus_kb.rag.embedders._latechunk_types import (
    TokenStates,
    import_torch,
)

# chars/4 approximation lives in late_chunk_core; this module owns pooling.

# Window/stride defaults moved to late_chunk_models (per-model facts, W2-c).


@runtime_checkable
class WindowScalar(Protocol):
    """0-dim tensor view (a norm result); tolist yields a Python float."""

    def tolist(self) -> float: ...


@runtime_checkable
class WindowMean(Protocol):
    """1-D tensor view: one window's pooled (unit) span vector."""

    def norm(self) -> WindowScalar: ...

    def __add__(self, other: WindowMean) -> WindowMean: ...

    def __truediv__(self, value: float) -> WindowMean: ...

    def tolist(self) -> list[float]: ...


@runtime_checkable
class WindowStates(Protocol):
    """2-D token-states view: ONE window's rows, already cut to seq_len."""

    def __len__(self) -> int: ...

    def __getitem__(self, key: slice) -> WindowStates: ...

    def mean(self, dim: int = 0, keepdim: bool = ...) -> WindowMean: ...


# ============================================================================
# Pure reference math (plain Python rows / lists)
# ============================================================================


def pool_span(hidden: TokenStates, start: int, end: int, seq_len: int) -> list[float]:
    """Mean-pool token states over [start, end) clamped into [1, seq_len).

    A span past the truncation point pools the final token instead of an
    empty slice; normalization keeps the zero-vector no-op contract.
    """
    lo = max(1, min(start, seq_len - 1))
    hi = min(end, seq_len - 1)
    if hi <= lo:
        hi = min(lo + 1, seq_len)
    span = hidden[0, lo:hi, :]
    return l2_normalize(span.mean(dim=0).tolist())


def pool_token_rows(rows: list[list[float]], start: int, end: int) -> list[float]:
    """Mean-pool plain token rows over [start, end), L2-normalized.

    The zero-vector no-op contract holds: all-zero rows pool to a zero
    vector instead of dividing by zero. Degenerate inputs (no rows) return
    the empty vector the caller's zero-check treats as degraded.
    """
    if not rows:
        return []
    lo = max(0, min(start, len(rows) - 1))
    hi = max(lo + 1, min(end, len(rows)))
    picked = rows[lo:hi]
    means = [sum(col) / len(picked) for col in zip(*picked, strict=True)]
    return l2_normalize(means)


def merge_poolings(poolings: list[list[float]]) -> list[float]:
    """Element-wise mean of per-window poolings, re-normalized.

    A chunk covered by >1 window gets the mean of its per-window poolings
    (unit vectors average to a shorter vector; the boundary contract is a
    unit norm, hence the renormalize). Zero poolings stay zero.
    """
    if not poolings:
        return []
    if len(poolings) == 1:
        return poolings[0]
    merged = [sum(p[i] for p in poolings) / len(poolings) for i in range(len(poolings[0]))]
    return l2_normalize(merged)


# ============================================================================
# Torch twin (document hot path; one vector tolist per chunk, scalar norm syncs only)
# ============================================================================


def pool_window_span(states: WindowStates, start: int, end: int) -> WindowMean:
    """Mean-pool one window's token states over [start, end), L2-normalized.

    The clamp mirrors ``pool_token_rows`` (spans past the window pool the
    final row; degenerate spans widen to one row). Returns the UNIT tensor
    — normalization runs on-device so the merge below keeps the pure
    reference's unit-then-mean semantics. The material claim: the
    seq_len x hidden matrix never becomes Python floats. The per-window
    norm readback in ``_unit`` is one scalar device round-trip per covering
    window — worth watching on GPU, never a matrix copy.
    """
    n = len(states)
    lo = max(0, min(start, n - 1))
    hi = max(lo + 1, min(end, n))
    pooled: WindowMean = states[lo:hi].mean(dim=0)
    return _unit(pooled)


def merge_span_poolings(poolings: list[WindowMean]) -> list[float]:
    """Mean of per-window unit poolings, re-normalized, one vector ``.tolist()``.

    Tensor-level twin of :func:`merge_poolings`: the averaged unit vectors
    stay a tensor through the merge and the renormalize; the only vector
    ``.tolist()`` happens on the final vector (``_unit``'s per-window norm
    readback is a scalar sync). Zero poolings stay zero (the zero-vector
    no-op contract).
    """
    if not poolings:
        return []
    total = poolings[0]
    for pooled in poolings[1:]:
        total = total + pooled
    merged = total / float(len(poolings))
    vector = l2_normalize(merged.tolist())
    assert_unit_or_zero(vector)
    return vector


def _unit(pooled: WindowMean) -> WindowMean:
    """Scale a pooled tensor to unit norm; zeros pass through untouched."""
    norm = pooled.norm().tolist()
    if norm == 0.0:
        return pooled
    return pooled / norm


def select_device() -> str:
    """The device the latechunk stack runs on: cuda, mps, or cpu.

    CUDA wins where the build exposes it; MPS counts only on darwin-arm64
    (Apple silicon); everything else is the honest CPU fallback.
    """
    torch = import_torch()
    if torch.cuda.is_available():
        return "cuda"
    on_apple_silicon = sys.platform == "darwin" and platform.machine() == "arm64"
    if on_apple_silicon and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def as_window_states(hidden: object, seq_len: int) -> WindowStates:
    """Cut a (1, seq, hidden) token-states tensor to its 2-D row view.

    One bridge for the typed boundary: the forward pass returns the 3-D
    protocol view; the document path pools from the sliced 2-D view so
    ``len(states)`` is the true seq_len and no full matrix leaves torch.
    """
    states = cast(TokenStates, hidden)
    return cast(WindowStates, states[0, 0:seq_len, :])


__all__ = [
    "as_window_states",
    "merge_poolings",
    "merge_span_poolings",
    "pool_span",
    "pool_token_rows",
    "pool_window_span",
    "select_device",
]
