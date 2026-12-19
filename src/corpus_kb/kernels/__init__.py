"""The kernel plane: tensor kernels between handlers and storage.

The derived-index plane (zero-drift program amendment, latency pass Wave
RA): arena read/write kernels live between handlers and storage, so the
import direction is ``handlers -> kernels -> storage``. A kernel imports
numpy and Arrow for its math and takes its storage connection as an
injected argument; it never imports upward (no api, tools, handlers, or
cli imports — pinned by an import-linter contract).

The arena is a DERIVED INDEX. ``chunks_vectors`` stays the source of
truth; a crash or a delete of the arena files loses nothing, because a
re-derive rebuilds them from the table. The arena files for one tenant
are one float32 matrix (unit-length rows, ``chunk_id`` order), one
fixed-stride id index, and one pointer file naming the live epoch.
"""

from __future__ import annotations

from corpus_kb.kernels.arena_derive import DeriveReport, derive_arena
from corpus_kb.kernels.arena_files import ArenaPointer, arena_root, read_pointer
from corpus_kb.kernels.arena_search import arena_top_k, forget_arena
from corpus_kb.kernels.arena_vram import VRAM_MIN_BYTES, VRAM_VARIANT, vram_available
from corpus_kb.kernels.bindings_reader import (
    KernelBinding,
    resolve_model_runtime_binding,
    resolve_vector_scan_binding,
)

__all__ = [
    "VRAM_MIN_BYTES",
    "VRAM_VARIANT",
    "ArenaPointer",
    "DeriveReport",
    "KernelBinding",
    "arena_root",
    "arena_top_k",
    "derive_arena",
    "forget_arena",
    "read_pointer",
    "resolve_model_runtime_binding",
    "resolve_vector_scan_binding",
    "vram_available",
]
